"""Medivh: the fusion of the two rankings, what ``auto`` searches by, and what a search returns."""

import dataclasses
import json
import logging
import os
import subprocess
import sys
from collections.abc import Iterator, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from karazhan import (
    KarazhanError,
    SearchResult,
    SearchResults,
    SourceNotFoundError,
    Tower,
    _aran,
    _attumen,
    _medivh,
    _moroes,
    evaluate_set,
)
from karazhan._cli import main
from karazhan._embedders import (
    DEFAULT_MODEL,
    EMBEDDERS,
    NEEDS_EXTRA,
    Embedded,
    HashingEmbedder,
)
from karazhan._tower import EMBEDDING_MODEL_ENV
from tests._git import write_files
from tests._sets import answer, question, write_golden, write_set

HASHING = HashingEmbedder.name
NOT_PULLED = f'the model {DEFAULT_MODEL} is not here yet; run "karazhan model pull"'
NOTES = {
    "guides/otter.md": "# Otters\n\nThe otter swims in the river and eats fish.\n",
    "guides/oak.md": "# Oaks\n\nThe oak drops its acorns in autumn.\n",
    "hammer.txt": "A hammer drives nails into wood.\n",
}
MODES = [mode for mode in _medivh.SEARCH_MODES if mode != _medivh.AUTO]


class Model(HashingEmbedder):
    """The hashing embedder, which can be told to be another model or a broken one."""

    def __init__(self) -> None:
        self.version = 1  # of its fingerprint
        self.broken = False
        self.queries: list[str] = []

    def fingerprint(self) -> dict[str, object]:
        return {**super().fingerprint(), "version": self.version}

    def embed_query(self, text: str) -> bytes:
        if self.broken:
            raise RuntimeError("the model\n  broke")
        self.queries.append(text)
        return super().embed_query(text)

    def embed_documents(self, texts: Sequence[str]) -> Embedded:
        return Embedded(
            [HashingEmbedder._vector(self, text) for text in texts], [False] * len(texts)
        )


@pytest.fixture(autouse=True)
def journal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> Model:
    """The configured embedder."""
    embedder = Model()
    monkeypatch.setitem(EMBEDDERS, HASHING, lambda: embedder)
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, HASHING)
    return embedder


def synced(root: Path, files: dict[str, str]) -> Tower:
    """A tower in ``root`` with the synced source ``docs`` of ``files``, opened to search it."""
    write_files(root / "docs", files)
    with Tower.create(root / "tower") as tower:
        tower.add_source(root / "docs", name="docs")
        tower.sync()
    return Tower.open(root / "tower")


@pytest.fixture
def notes(tmp_path: Path, model: Model) -> Iterator[Tower]:
    """A tower of the three notes, embedded."""
    with synced(tmp_path, NOTES) as tower:
        yield tower


def reopened(tower: Tower) -> Tower:
    """The same tower with the configuration as it is now."""
    return Tower.open(tower.path.parent.parent)


def change(tower: Tower, sql: str, *values: object) -> None:
    with closing(_moroes.connect(tower.path)) as connection:
        connection.execute(sql, values)


def paths(results: Sequence[SearchResult]) -> list[str]:
    return [result.path for result in results]


# The fusion.


def hit(passage: int, snippet: str = "") -> _moroes.Hit:
    return _moroes.Hit(
        passage, "docs", "a.md", "", "[]", 1, 1, "", snippet, 9.0, "", "", None, None
    )


def test_the_fusion_scores_a_passage_by_its_ranks_from_one_with_the_constant_sixty() -> None:
    lexical = [hit(1, "lexical 1"), hit(2, "lexical 2")]
    vector = [hit(3, "vector 3"), hit(1, "vector 1")]

    found = _medivh._fused(lexical, vector)

    assert _medivh.RRF_CONSTANT == 60
    assert [(h.id, h.score) for h in found] == [
        (1, 1 / 61 + 1 / 62),  # in both
        (3, 1 / 61),
        (2, 1 / 62),
    ]
    assert [h.snippet for h in found] == ["lexical 1", "vector 3", "lexical 2"]


def test_equal_fused_scores_go_in_the_order_of_the_passage_ids() -> None:
    found = _medivh._fused([hit(7), hit(2)], [hit(5), hit(9)])

    assert [h.id for h in found] == [5, 7, 2, 9]


@pytest.mark.parametrize("empty", ["lexical", "vector"])
def test_with_one_side_empty_the_fusion_is_the_ranking_of_the_other(empty: str) -> None:
    ranking = [hit(4), hit(1), hit(3)]

    lexical, vector = ([], ranking) if empty == "lexical" else (ranking, [])

    assert [h.id for h in _medivh._fused(lexical, vector)] == [4, 1, 3]


@pytest.mark.parametrize(
    ("limit", "depth"),
    [(1, 20), (10, 20), (11, 22), (25, 50), (_medivh.MAX_LIMIT, _medivh.MAX_LIMIT)],
)
def test_each_side_of_a_hybrid_search_gives_twice_the_limit_and_twenty_at_least(
    notes: Tower, monkeypatch: pytest.MonkeyPatch, limit: int, depth: int
) -> None:
    asked: list[int] = []
    words, meaning = _attumen.search, _aran.Vectors.nearest

    def by_words(*arguments: Any) -> list[_moroes.Hit]:
        asked.append(arguments[2])
        return words(*arguments)

    def by_meaning(vectors: _aran.Vectors, *arguments: Any) -> list[_moroes.Hit]:
        asked.append(arguments[2])
        return meaning(vectors, *arguments)

    monkeypatch.setattr(_attumen, "search", by_words)
    monkeypatch.setattr(_aran.Vectors, "nearest", by_meaning)

    notes.search("otter", limit=limit)

    assert _medivh.CANDIDATES == 20
    assert asked == [depth, depth]


def test_a_limit_past_the_candidates_is_filled(tmp_path: Path, model: Model) -> None:
    files = {f"n{number:02d}.txt": f"zebra {number}\n" for number in range(45)}

    with synced(tmp_path, files) as tower:
        assert len(tower.search("zebra", limit=30)) == 30
        assert len(tower.search("zebra", limit=100)) == 45


def test_a_hybrid_search_finds_what_either_side_finds(notes: Tower) -> None:
    query = "otter acorns"
    lexical = notes.search(query, mode="lexical")
    vector = notes.search(query, mode="vector")

    found = notes.search(query, mode="hybrid")

    assert sorted(paths(found)) == sorted({*paths(lexical), *paths(vector)})
    ranks = {path: rank for rank, path in enumerate(paths(lexical), 1)}
    nearness = {path: rank for rank, path in enumerate(paths(vector), 1)}
    for result in found:
        both = [side[result.path] for side in (ranks, nearness) if result.path in side]
        assert result.score == pytest.approx(sum(1 / (60 + rank) for rank in both))
    by_words = {r.path: r.snippet for r in lexical}
    by_meaning = {r.path: r.snippet for r in vector}
    for result in found:
        assert result.snippet == by_words.get(result.path, by_meaning.get(result.path))


def test_a_hybrid_search_whose_words_find_nothing_is_the_vector_ranking(notes: Tower) -> None:
    query = "zzzz"

    assert list(notes.search(query, mode="lexical")) == []
    assert paths(notes.search(query)) == paths(notes.search(query, mode="vector"))


def test_both_sides_of_a_search_read_one_snapshot(
    tmp_path: Path, model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "wal")  # a reader there does not stop a writer
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.1)  # the sync's checkpoint waits for it
    nearest = _aran.Vectors.nearest

    with synced(tmp_path, {"a.txt": "alpha beta\n"}) as tower:

        def nearest_then_rewrite(vectors: _aran.Vectors, *arguments: Any) -> list[_moroes.Hit]:
            found = nearest(vectors, *arguments)
            monkeypatch.setattr(_aran.Vectors, "nearest", nearest)
            write_files(tmp_path / "docs", {"a.txt": "alpha beta gamma\n"})
            with reopened(tower) as other:  # another process commits between the two sides
                other.sync()
            return found

        monkeypatch.setattr(_aran.Vectors, "nearest", nearest_then_rewrite)

        first = tower.search("alpha", mode="hybrid")

        assert [r.text for r in first] == ["alpha beta"]  # the old passage, once
        assert [r.text for r in tower.search("alpha", mode="hybrid")] == ["alpha beta gamma"]


# What auto searches by.


def test_auto_is_hybrid_when_the_vectors_can_be_used(
    notes: Tower, caplog: pytest.LogCaptureFixture
) -> None:
    found = notes.search("otter")

    assert found.mode == "hybrid"
    assert found == notes.search("otter", mode="hybrid")
    assert caplog.messages == []


def test_auto_with_no_model_is_lexical_and_silent(
    notes: Tower, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, _aran.NONE)

    with reopened(notes) as tower:
        found = tower.search("otter")

        assert found.mode == "lexical"
        assert found == tower.search("otter", mode="lexical")
    assert caplog.messages == []


@pytest.mark.parametrize("configured", [_aran.AUTO, DEFAULT_MODEL, HASHING])
def test_auto_without_vectors_is_lexical_silent_and_imports_no_numpy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: str
) -> None:
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, _aran.NONE)
    synced(tmp_path, NOTES).close()
    code = (
        "import sys; from karazhan import Tower\n"
        "with Tower.open(sys.argv[1]) as tower:\n"
        "    found = tower.search('otter')\n"
        "print(found.mode, len(found), 'numpy' in sys.modules, 'onnxruntime' in sys.modules)\n"
    )

    done = subprocess.run(  # noqa: S603 - this interpreter, running the lines above
        [sys.executable, "-c", code, str(tmp_path / "tower")],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, EMBEDDING_MODEL_ENV: configured},
    )

    assert (done.stdout, done.stderr) == ("lexical 1 False False\n", "")


def unusable(case: str, tower: Tower, model: Model, monkeypatch: pytest.MonkeyPatch) -> str:
    """Make the tower's vectors unusable in the way ``case`` names; return the reason."""
    if case == "not pulled":
        monkeypatch.setenv(EMBEDDING_MODEL_ENV, _aran.AUTO)
        return NOT_PULLED
    if case == "no extra":
        monkeypatch.setitem(sys.modules, "numpy", None)
        return NEEDS_EXTRA
    if case == "stale":
        model.version = 2
        return _aran.STALE_VECTORS
    if case == "short vector":
        change(tower, "UPDATE vectors SET vector = zeroblob(3) WHERE passage_id = 2")
        return 'a vector in the tower does not have 256 dimensions; run "karazhan sync --reembed"'
    model.broken = True
    return f"cannot embed with {HASHING}: the model broke"


UNUSABLE = ["not pulled", "no extra", "stale", "short vector", "broken model"]


@pytest.mark.parametrize("case", UNUSABLE)
def test_auto_searches_by_words_and_says_why_once_when_the_vectors_cannot_be_used(
    notes: Tower,
    model: Model,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    case: str,
) -> None:
    reason = unusable(case, notes, model, monkeypatch)

    with reopened(notes) as tower:
        found = tower.search("otter")

        assert caplog.record_tuples == [
            ("karazhan._medivh", logging.WARNING, f"searched by words only: {reason}")
        ]
        assert found.mode == "lexical"
        assert found == tower.search("otter", mode="lexical")


@pytest.mark.parametrize("mode", ["hybrid", "vector"])
@pytest.mark.parametrize("case", UNUSABLE)
def test_an_explicit_mode_raises_when_the_vectors_cannot_be_used(
    notes: Tower, model: Model, monkeypatch: pytest.MonkeyPatch, case: str, mode: str
) -> None:
    reason = unusable(case, notes, model, monkeypatch)

    with reopened(notes) as tower, pytest.raises(KarazhanError) as error:
        tower.search("otter", mode=mode)

    assert str(error.value) == reason


@pytest.mark.parametrize(
    ("configured", "message"), [(_aran.NONE, _aran.NOTHING_EMBEDS), (HASHING, _aran.NO_VECTORS)]
)
@pytest.mark.parametrize("mode", ["hybrid", "vector"])
def test_an_explicit_mode_raises_on_a_tower_without_vectors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    configured: str,
    message: str,
    mode: str,
) -> None:
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, _aran.NONE)
    synced(tmp_path, NOTES).close()
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, configured)

    with Tower.open(tmp_path / "tower") as tower, pytest.raises(KarazhanError) as error:
        tower.search("otter", mode=mode)

    assert str(error.value) == message


@pytest.mark.parametrize("mode", _medivh.SEARCH_MODES)
def test_an_unknown_source_or_type_is_an_error_in_every_mode(
    notes: Tower, model: Model, caplog: pytest.LogCaptureFixture, mode: str
) -> None:
    model.version = 2  # nor is it swallowed where auto would search by words

    with pytest.raises(SourceNotFoundError, match="nowhere"):
        notes.search("otter", sources="nowhere", mode=mode)
    with pytest.raises(KarazhanError, match="no file type named 'doc'"):
        notes.search("otter", types="doc", mode=mode)
    assert caplog.messages == []


@pytest.mark.parametrize("mode", _medivh.SEARCH_MODES)
def test_a_blank_query_finds_nothing_in_every_mode(notes: Tower, model: Model, mode: str) -> None:
    found = notes.search(" \n\t ", mode=mode)

    assert list(found) == []
    assert model.queries == []


@pytest.mark.parametrize("mode", MODES)
def test_the_filters_narrow_every_mode(notes: Tower, mode: str) -> None:
    assert paths(notes.search("hammer otter", paths="guides/*", mode=mode))[0] == "guides/otter.md"
    assert "hammer.txt" not in paths(notes.search("hammer", paths="guides/*", mode=mode))
    assert paths(notes.search("hammer", types="text", mode=mode)) == ["hammer.txt"]


# What a search returns.


def test_search_results_are_a_sequence_of_the_results(notes: Tower) -> None:
    found = notes.search("otter oak")

    assert isinstance(found, SearchResults)
    assert isinstance(found, Sequence)
    assert (found.query, found.mode) == ("otter oak", "hybrid")
    assert len(found) == len(found.results) == 3
    assert tuple(found) == found.results
    assert found[0] is found.results[0]
    assert found[-1] is found.results[-1]
    assert found[1:] == found.results[1:]
    assert found.results[1] in found
    assert bool(found)
    assert not notes.search("")
    with pytest.raises(IndexError):
        found[3]
    with pytest.raises(dataclasses.FrozenInstanceError):
        found.mode = "lexical"  # type: ignore[misc]


@pytest.mark.parametrize("mode", MODES)
def test_the_document_of_a_search_names_the_mode_that_ran(notes: Tower, mode: str) -> None:
    found = notes.search("otter", mode=mode)

    document = found.to_dict()

    assert list(document) == ["schema_version", "query", "mode", "results"]
    assert (document["schema_version"], document["query"], document["mode"]) == (1, "otter", mode)
    assert document["results"] == [result._fields() for result in found]
    assert json.loads(json.dumps(document)) == document


def test_search_on_the_command_line_is_hybrid_and_names_the_mode_at_a_terminal(
    notes: Tower, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("karazhan._cli._is_terminal", lambda: True)
    tower = ["--tower", str(notes.path.parent.parent)]

    text = CliRunner().invoke(main, ["search", "otter", *tower])
    document = json.loads(CliRunner().invoke(main, ["search", "otter", "--json", *tower]).stdout)

    assert text.stderr.startswith("Medivh found 3 passages in ")
    assert text.stderr.endswith(" ms (hybrid)\n")
    assert document["mode"] == "hybrid"


# Evaluation.

QUESTIONS = [
    question("otter", "otter river", answer("guides/otter.md")),
    question("nail", "hammer nails", answer("hammer.txt")),
]


def test_an_evaluation_under_auto_is_hybrid_and_warns_of_a_missing_vector_once(
    notes: Tower, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    change(notes, "DELETE FROM vectors WHERE passage_id = (SELECT min(passage_id) FROM vectors)")

    report = notes.evaluate(write_golden(tmp_path / "golden.jsonl", QUESTIONS))

    assert report.mode == "hybrid"
    assert caplog.messages == ['1 passage has no vector yet; run "karazhan sync"']


def test_an_evaluation_under_auto_settles_on_words_once(
    notes: Tower, model: Model, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    golden = write_golden(tmp_path / "golden.jsonl", QUESTIONS)
    model.broken = True

    report = notes.evaluate(golden)

    assert report.mode == "lexical"
    assert report.questions == notes.evaluate(golden, mode="lexical").questions
    assert caplog.messages == [
        f"searched by words only: cannot embed with {HASHING}: the model broke"
    ]


@pytest.mark.parametrize("mode", ["hybrid", "vector"])
def test_an_evaluation_in_an_explicit_mode_raises_before_the_first_question(
    notes: Tower, model: Model, tmp_path: Path, mode: str
) -> None:
    golden = write_golden(tmp_path / "golden.jsonl", QUESTIONS)
    model.broken = True

    with pytest.raises(KarazhanError, match="the model broke"):
        notes.evaluate(golden, mode=mode)


@pytest.mark.parametrize("mode", MODES)
def test_an_evaluation_scores_what_a_search_returns(
    notes: Tower, tmp_path: Path, mode: str
) -> None:
    report = notes.evaluate(write_golden(tmp_path / "golden.jsonl", QUESTIONS), mode=mode)

    assert report.mode == mode
    assert [score.returned for score in report.questions] == [
        len(notes.search(row["question"], mode=mode))  # type: ignore[arg-type]
        for row in QUESTIONS
    ]


def test_a_set_under_auto_is_scored_hybrid_when_the_corpus_can_be_embedded(
    tmp_path: Path, model: Model
) -> None:
    report = evaluate_set(write_set(tmp_path / "set"))

    assert report.mode == "hybrid"
    assert report.fingerprint["embedding"] == {**model.fingerprint(), "template": 1}


@pytest.mark.parametrize(
    ("configured", "warnings"),
    [
        (_aran.NONE, []),
        (_aran.AUTO, []),
        (DEFAULT_MODEL, [f"searched by words only: {NOT_PULLED}"]),
    ],
)
def test_a_set_under_auto_is_scored_by_words_when_the_corpus_cannot_be_embedded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    configured: str,
    warnings: list[str],
) -> None:
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, configured)

    report = evaluate_set(write_set(tmp_path / "set"))

    assert report.mode == "lexical"
    assert report.fingerprint["embedding"] is None
    assert caplog.messages == warnings
