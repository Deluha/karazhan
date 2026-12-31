"""Medivh's reranking: what the reranker reads, what its order and scores do to a search and an
evaluation, how it is configured and how its failures are reported."""

import json
import math
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from click.testing import CliRunner

from karazhan import EvalReport, KarazhanError, Tower, _medivh, evaluate_set
from karazhan._cli import main
from karazhan._embedders import HashingEmbedder
from karazhan._errors import ConfigError
from karazhan._rerankers import RERANKERS, OverlapReranker
from karazhan._tower import EMBEDDING_MODEL_ENV, RERANKER_ENV, Layout, create_layout, load_config
from tests._git import write_files
from tests._sets import answer, question, write_golden, write_set

OVERLAP = OverlapReranker.name
# By its words "otter" finds the three in this order, as the shorter the passage the better.
NOTES = {
    "a.txt": "otter\n",
    "b.txt": "otter swims far\n",
    "c.txt": "otter swims far in cold rain\n",
}


class Scripted:
    """A reranker that scores a text as ``rule`` says and records what it was asked."""

    name = "scripted"

    def __init__(self) -> None:
        self.rule: Callable[[str], float] = len
        self.asked: list[tuple[str, list[str]]] = []

    def score(self, query: str, texts: Sequence[str]) -> Sequence[float]:
        self.asked.append((query, list(texts)))
        return [self.rule(text) for text in texts]


@pytest.fixture(autouse=True)
def journal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")


@pytest.fixture
def scripted(monkeypatch: pytest.MonkeyPatch) -> Scripted:
    """The configured reranker."""
    reranker = Scripted()
    monkeypatch.setitem(RERANKERS, reranker.name, lambda: reranker)
    monkeypatch.setenv(RERANKER_ENV, reranker.name)
    return reranker


def synced(root: Path, files: dict[str, str]) -> Tower:
    """A tower in ``root`` with the synced source ``docs`` of ``files``, opened to search it."""
    write_files(root / "docs", files)
    with Tower.create(root / "tower") as tower:
        tower.add_source(root / "docs", name="docs")
        tower.sync()
    return Tower.open(root / "tower")


@pytest.fixture
def notes(tmp_path: Path, scripted: Scripted) -> Iterator[Tower]:
    with synced(tmp_path, NOTES) as tower:
        yield tower


def found(tower: Tower, query: str = "otter", limit: int = 10) -> list[tuple[str, float]]:
    return [(result.path, result.score) for result in tower.search(query, limit=limit)]


def test_the_overlap_reranker_scores_the_share_of_the_questions_words_in_a_text() -> None:
    scores = OverlapReranker().score(
        "The otter the RIVER", ["the river otter", "an Otter", "a river\nbank", "otters"]
    )

    assert scores == [1.0, 1 / 3, 1 / 3, 0.0]
    assert OverlapReranker().score("?!", ["?!"]) == [0.0]


def test_the_results_take_the_rerankers_order_and_scores(notes: Tower, scripted: Scripted) -> None:
    assert found(notes) == [("c.txt", 28.0), ("b.txt", 15.0), ("a.txt", 5.0)]
    assert notes.search("otter").reranker == "scripted"


def test_equal_scores_keep_the_order_of_the_search(notes: Tower, scripted: Scripted) -> None:
    scripted.rule = lambda text: float("rain" in text)

    assert [path for path, _score in found(notes)] == ["c.txt", "a.txt", "b.txt"]


def test_the_reranker_reads_the_question_and_each_passage_as_it_is_embedded(
    tmp_path: Path, scripted: Scripted
) -> None:
    with synced(tmp_path, {"oak.md": "# Trees\n\n## Oaks\n\nThe oak drops acorns.\n"}) as tower:
        tower.search("acorns?")

    [(query, [text])] = scripted.asked
    assert query == "acorns?"
    assert text.startswith("Trees > Oaks\n")
    assert text.endswith("The oak drops acorns.")


def test_the_reranker_runs_before_the_list_is_cut_to_the_limit(notes: Tower) -> None:
    assert found(notes, limit=1) == [("c.txt", 28.0)]


def test_the_candidates_past_those_read_keep_their_order_with_the_lowest_score(
    notes: Tower, scripted: Scripted, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_medivh, "RERANKED", 2)

    # c.txt, the longest, is third by its words: never read, however well it would score.
    assert found(notes) == [("b.txt", 15.0), ("a.txt", 5.0), ("c.txt", 5.0)]
    assert [len(texts) for _query, texts in scripted.asked] == [2]


def test_a_search_reads_fifty_candidates_at_most(tmp_path: Path, scripted: Scripted) -> None:
    files = {f"{number:02}.txt": f"otter number{number}\n" for number in range(60)}

    with synced(tmp_path, files) as tower:
        results = tower.search("otter", limit=60)

    assert _medivh.RERANKED == 50
    assert [len(texts) for _query, texts in scripted.asked] == [50]
    assert len(results) == 60


def test_a_search_that_finds_nothing_asks_no_reranker(notes: Tower, scripted: Scripted) -> None:
    results = notes.search("walrus")

    assert not results
    assert results.reranker == "scripted"
    assert scripted.asked == []


def test_nothing_reranks_unless_configured(notes: Tower, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(RERANKER_ENV)

    with Tower.open(notes.path.parent.parent) as tower:
        results = tower.search("otter")

    assert [result.path for result in results] == ["a.txt", "b.txt", "c.txt"]
    assert results.reranker is None
    assert results.to_dict()["reranker"] is None


@pytest.mark.parametrize("mode", ["auto", "hybrid", "vector", "lexical"])
def test_every_mode_is_reranked(
    tmp_path: Path, scripted: Scripted, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, HashingEmbedder.name)

    with synced(tmp_path, NOTES) as tower:
        results = tower.search("otter", mode=mode)

    assert [result.path for result in results] == ["c.txt", "b.txt", "a.txt"]
    assert list(results.to_dict())[2:4] == ["mode", "reranker"]


def _fails(text: str) -> float:
    raise RuntimeError("the model\n  broke")


@pytest.mark.parametrize(
    ("score", "message"),
    [
        (lambda _query, texts: [_fails(text) for text in texts], "the model broke"),
        (
            lambda _query, texts: [1.0],
            r"it did not return one score for each passage \(1 for 3\)",
        ),
        (lambda _query, texts: [math.nan for _ in texts], "a score is not a finite number"),
        (lambda _query, texts: [math.inf for _ in texts], "a score is not a finite number"),
        (lambda _query, texts: [None for _ in texts], "float"),
    ],
)
@pytest.mark.parametrize("mode", ["auto", "lexical"])
def test_a_reranker_that_fails_is_an_error_that_names_it(
    notes: Tower,
    scripted: Scripted,
    monkeypatch: pytest.MonkeyPatch,
    score: Callable[[str, Sequence[str]], Sequence[float]],
    message: str,
    mode: str,
) -> None:
    monkeypatch.setattr(scripted, "score", score)

    with pytest.raises(KarazhanError, match=f"cannot rerank with scripted: .*{message}"):
        notes.search("otter", mode=mode)


# The configuration.


def test_the_reranker_is_none_unless_the_file_or_the_environment_names_one(
    tmp_path: Path,
) -> None:
    layout = create_layout(tmp_path, {})

    assert load_config(layout, {}).reranker == "none"
    layout.config.write_text("", encoding="utf-8")  # as a tower made before the key
    assert load_config(layout, {}).reranker == "none"
    layout.config.write_text(f'[search]\nreranker = "{OVERLAP}"\n', encoding="utf-8")
    assert load_config(layout, {}).reranker == OVERLAP
    assert load_config(layout, {RERANKER_ENV: ""}).reranker == OVERLAP
    assert load_config(layout, {RERANKER_ENV: "none"}).reranker == "none"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[search]\nreranker = "bert"\n', "reranker in .* is 'bert'; use one of none, overlap"),
        ("[search]\nreranker = 3\n", "reranker in .* is 3; use one of"),
        ("[search]\nmodel = 1\n", r"unknown configuration key 'search\.model'"),
        ("search = 3\n", "'search' must be a table"),
    ],
)
def test_a_bad_search_table_is_an_error(tmp_path: Path, text: str, message: str) -> None:
    layout = create_layout(tmp_path, {})
    layout.config.write_text(text, encoding="utf-8")

    with pytest.raises(ConfigError, match=message):
        load_config(layout, {})


def test_an_unknown_reranker_in_the_environment_names_the_variable() -> None:
    with pytest.raises(ConfigError, match="KARAZHAN_RERANKER is 'bert'; use one of none, "):
        load_config(Layout(Path("nowhere")), {RERANKER_ENV: "bert"})


# The evaluation.

QUESTIONS = [question("q1", "otter", answer("c.txt"))]


def test_an_evaluation_scores_the_reranked_results_and_names_the_reranker(
    notes: Tower, tmp_path: Path
) -> None:
    report = notes.evaluate(write_golden(tmp_path / "golden.jsonl", QUESTIONS))

    assert report.reranker == "scripted"
    assert report.overall.mrr_at_10 == 1.0
    assert list(report.to_dict())[1:3] == ["mode", "reranker"]
    assert EvalReport.from_dict(report.to_dict()) == report


def test_a_report_without_the_reranker_key_is_read_as_one_of_none(tmp_path: Path) -> None:
    report = evaluate_set(write_set(tmp_path / "set"))
    document = report.to_dict()
    assert document.pop("reranker") is None

    assert EvalReport.from_dict(document) == report
    with pytest.raises(KarazhanError, match="'reranker' must be a string"):
        EvalReport.from_dict({**document, "reranker": 3})


def test_a_set_is_scored_with_the_reranker_the_environment_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(RERANKER_ENV, OVERLAP)

    assert evaluate_set(write_set(tmp_path / "set")).reranker == OVERLAP


def test_eval_names_the_reranker_and_notes_a_baseline_of_another(tmp_path: Path) -> None:
    where = str(write_set(tmp_path / "set"))
    baseline = tmp_path / "baseline.json"
    report = replace(evaluate_set(where), reranker=None)
    baseline.write_text(json.dumps(report.to_dict()), encoding="utf-8")
    arguments = ["eval", "--set", where, "--baseline", str(baseline)]

    plain = CliRunner().invoke(main, arguments)
    reranked = CliRunner().invoke(main, arguments, env={RERANKER_ENV: OVERLAP})

    assert "reranke" not in plain.stdout
    assert "lexical search, reranked by overlap\n" in reranked.stdout
    assert "note: the baseline's reranker is none, this run's is overlap" in reranked.stdout
