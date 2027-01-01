"""tools/check_retrieval.py: the gate against the baseline, and the bundled set it scores."""

import json
import re
import sys
import tomllib
from collections import Counter
from pathlib import Path

import pytest

from karazhan import Difference, EvalComparison, _aran, _attumen, _moroes
from karazhan._benchmarks import set_digest
from karazhan._chess import Question, load_golden, load_report
from karazhan._embedders import NEEDS_EXTRA, HashingEmbedder
from tests._sets import question as golden_question
from tests._sets import write_set
from tools import check_retrieval

BUNDLED = check_retrieval.ROOT / check_retrieval.EVALUATION
needs_bundled_set = pytest.mark.skipif(
    not BUNDLED.is_dir(), reason="the sdist carries no evaluation set"
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A tree whose evaluation set is a small one with three answered questions."""
    write_set(tmp_path / check_retrieval.EVALUATION)
    return tmp_path


def run(root: Path, *arguments: str) -> int:
    return check_retrieval.main(arguments, root)


def lose(monkeypatch: pytest.MonkeyPatch, *words: str) -> None:
    """Make search return nothing for a question that holds one of ``words``."""
    search = _attumen.search

    def lossy(
        connection: _moroes.Connection, query: str, limit: int, filters: _moroes.Filters
    ) -> list[_moroes.Hit]:
        if any(word in query for word in words):
            return []
        return search(connection, query, limit, filters)

    monkeypatch.setattr(_attumen, "search", lossy)


def test_scores_equal_to_the_baseline_pass(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(root, "--update") == 0
    capsys.readouterr()

    assert run(root) == 0
    out, err = capsys.readouterr()
    assert "keyword  ndcg_at_10    1.0000  1.0000     +0.0000" in out
    assert "overall  recall_at_10  1.0000  1.0000     +0.0000" in out
    assert "significantly" not in out
    assert err == ""


@pytest.mark.parametrize("mode", ["vector", "hybrid"])
@pytest.mark.parametrize("model", ["none", "auto"])
def test_the_modes_with_vectors_are_scored_with_the_hashing_embedder_whatever_the_environment_says(
    model: str,
    mode: str,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("KARAZHAN_EMBEDDING_MODEL", model)

    assert run(root, "--update") == 0
    assert run(root) == 0

    baseline = load_report(check_retrieval.baseline_path(root, mode))
    assert baseline.mode == mode
    assert baseline.fingerprint["embedding"] == {
        **HashingEmbedder().fingerprint(),
        "template": _aran.TEMPLATE_VERSION,
    }
    assert f"retrieval, {mode}: small 2" in capsys.readouterr().out


@pytest.mark.parametrize("mode", ["lexical", "vector", "hybrid"])
def test_nothing_reranks_what_the_gate_scores_whatever_the_environment_says(
    mode: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_RERANKER", "overlap")

    assert run(root, "--update") == 0

    assert load_report(check_retrieval.baseline_path(root, mode)).reranker is None


def test_without_numpy_the_modes_with_vectors_fail_with_the_remedy(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run(root, "--update")
    monkeypatch.setitem(sys.modules, "numpy", None)
    capsys.readouterr()

    assert run(root) == 1
    out = capsys.readouterr().out
    assert f"retrieval: vector: {NEEDS_EXTRA}" in out
    assert f"retrieval: hybrid: {NEEDS_EXTRA}" in out
    assert "overall  recall_at_10  1.0000  1.0000     +0.0000" in out  # the lexical mode ran


def test_a_significant_drop_fails_and_names_the_remedy(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run(root, "--update")
    lose(monkeypatch, "otter", "oak", "nail")

    assert run(root) == 1
    out = capsys.readouterr().out
    for metric in check_retrieval.GATED:
        assert (
            f"lexical {metric} is significantly worse than its baseline: 1.0000 to 0.0000"
            " (difference -1.0000, 95 % interval -1.0000 to -1.0000)" in out
        )
    assert "owner's sign-off" in out
    assert check_retrieval.ACCEPT_DROP in out


@pytest.mark.parametrize(
    ("lost", "significant"), [(("otter", "oak", "nail"), True), (("otter",), False)]
)
def test_update_keeps_the_higher_baseline_until_the_drop_is_accepted(
    lost: tuple[str, ...],
    significant: bool,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run(root, "--update")
    baseline = check_retrieval.baseline_path(root, "lexical")
    higher = baseline.read_bytes()
    lose(monkeypatch, *lost)
    capsys.readouterr()

    assert run(root, "--update") == 1
    out = capsys.readouterr().out
    assert baseline.read_bytes() == higher
    assert "baseline not written, as ndcg_at_10 and recall_at_10 would go down" in out
    assert f'{check_retrieval.ACCEPT_DROP} lexical"' in out
    assert ("needs the owner's sign-off" in out) == significant

    assert run(root, "--update", "--accept-drop", "lexical") == 0
    out = capsys.readouterr().out
    assert baseline.read_bytes() != higher
    assert ("needs the owner's sign-off" in out) == significant
    assert f"baseline written to {baseline}\n" in out


def test_accepting_a_drop_goes_with_update_only(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        run(root, "--accept-drop", "lexical")

    assert stopped.value.code == 2
    assert "--accept-drop goes with --update" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--accept-drop"], "expected one argument"),
        (["--accept-drop", "semantic"], "invalid choice: 'semantic'"),
    ],
)
def test_accepting_a_drop_names_a_mode(
    arguments: list[str], message: str, root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        run(root, "--update", *arguments)

    assert stopped.value.code == 2
    assert message in capsys.readouterr().err


def test_a_drop_accepted_in_one_mode_keeps_the_baseline_of_the_other(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run(root, "--update")
    lexical = check_retrieval.baseline_path(root, "lexical")
    vector = check_retrieval.baseline_path(root, "vector")
    lexical_before, vector_before = lexical.read_bytes(), vector.read_bytes()
    lose(monkeypatch, "otter")  # one question of three: not significant, so the gate passes
    monkeypatch.setattr(_aran.Vectors, "nearest", lambda *args, **kwargs: [])
    capsys.readouterr()

    assert run(root) == 1
    assert f'{check_retrieval.ACCEPT_DROP} vector"' in capsys.readouterr().out

    assert run(root, "--update", "--accept-drop", "vector") == 1
    out = capsys.readouterr().out
    assert lexical.read_bytes() == lexical_before
    assert vector.read_bytes() != vector_before
    assert "lexical: baseline not written" in out
    assert f"vector: baseline written to {vector}" in out
    assert "hybrid: baseline not written" in out  # it lost what either side of it lost

    every = [word for mode in check_retrieval.MODES for word in ("--accept-drop", mode)]
    assert run(root, "--update", *every) == 0
    assert lexical.read_bytes() != lexical_before


def test_a_baseline_of_another_mode_fails_until_it_is_updated(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(root, "--update")
    baseline = check_retrieval.baseline_path(root, "lexical")
    document = json.loads(baseline.read_bytes())
    baseline.write_text(json.dumps({**document, "mode": "vector"}), encoding="utf-8")
    capsys.readouterr()

    assert run(root) == 1
    assert "the baseline is of the mode 'vector', not 'lexical'" in capsys.readouterr().out
    assert run(root, "--update") == 0
    assert run(root) == 0


def test_a_drop_that_is_not_significant_passes(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run(root, "--update")
    lose(monkeypatch, "otter")

    assert run(root) == 0
    assert "overall  recall_at_10  1.0000  0.6667     -0.3333" in capsys.readouterr().out


def test_a_significant_gain_passes_and_suggests_a_new_baseline(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with monkeypatch.context() as earlier:
        lose(earlier, "otter", "oak", "nail")
        run(root, "--update")
    capsys.readouterr()

    assert run(root) == 0
    advice = capsys.readouterr().err  # which tools/verify.py shows for a step that passes
    assert "significantly better than the baseline" in advice
    assert check_retrieval.UPDATE in advice


def test_a_gain_beside_a_lower_metric_warns_that_update_will_refuse(
    root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run(root, "--update")
    baseline = check_retrieval.baseline_path(root, "lexical")
    kept = baseline.read_bytes()
    mixed = EvalComparison(
        overall={
            "ndcg_at_10": Difference(0.5, 0.7, 0.2, 0.1, 0.3),
            "recall_at_10": Difference(0.9, 0.8, -0.1, -0.2, 0.0),
        },
        strata={},
    )
    monkeypatch.setattr(check_retrieval, "compare", lambda before, after: mixed)
    capsys.readouterr()

    assert run(root) == 0
    advice = capsys.readouterr().err
    assert "ndcg_at_10 significantly better than the baseline, but recall_at_10 is lower" in advice
    assert f'"{check_retrieval.UPDATE}" will refuse' in advice
    assert f'"{check_retrieval.ACCEPT_DROP} lexical" needs the maintainer\'s sign-off' in advice

    assert run(root, "--update") == 1
    assert "baseline not written, as recall_at_10 would go down" in capsys.readouterr().out
    assert baseline.read_bytes() == kept


def test_a_set_without_an_answered_question_is_a_problem_not_a_crash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_set(tmp_path / check_retrieval.EVALUATION, [golden_question("moon", "lunar eclipse")])
    run(tmp_path, "--update")  # there is no baseline yet to compare with
    capsys.readouterr()

    for arguments in ((), ("--update",), ("--update", "--accept-drop", "lexical")):
        assert run(tmp_path, *arguments) == 1
        assert "lexical: no question of the set has an answer" in capsys.readouterr().out


def test_a_baseline_of_another_set_fails_until_it_is_updated(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run(root, "--update")
    changed = root / check_retrieval.EVALUATION / "corpus" / "tools.txt"
    changed.write_bytes(b"A hammer drives a nail into oak.\n")
    capsys.readouterr()

    assert run(root) == 1
    out = capsys.readouterr().out
    assert "digests differ" in out
    assert check_retrieval.UPDATE in out
    assert run(root, "--update") == 0
    assert run(root) == 0


def test_a_missing_baseline_fails(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(root) == 1

    out = capsys.readouterr().out
    assert "cannot read" in out
    assert check_retrieval.UPDATE in out
    assert not check_retrieval.baseline_path(root, "lexical").exists()


def test_a_set_that_cannot_be_scored_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(tmp_path, "--update") == 1
    assert "not an evaluation set" in capsys.readouterr().out


def bundled_questions() -> tuple[Question, ...]:
    return load_golden(BUNDLED / "questions.jsonl").questions


@needs_bundled_set
def test_the_bundled_set_holds_sixty_questions_of_each_stratum() -> None:
    strata = Counter(question.stratum for question in bundled_questions())

    assert strata == dict.fromkeys(("exact", "question", "paraphrase", "spread", "none"), 60)


@needs_bundled_set
def test_only_the_questions_of_the_stratum_none_have_no_answer() -> None:
    for question in bundled_questions():
        assert bool(question.answers) == (question.stratum != "none"), question.id
        if question.stratum == "spread":
            assert len(question.answers) >= 2, question.id


@needs_bundled_set
def test_every_bundled_answer_is_lines_of_a_document_of_the_corpus() -> None:
    for question in bundled_questions():
        for found in question.answers:
            document = BUNDLED / "corpus" / found.path
            assert document.is_file(), (question.id, found.path)
            # Lines as the chunker counts them: split at newlines only, not as splitlines does.
            held = document.read_bytes().removesuffix(b"\n").count(b"\n") + 1
            assert found.lines is not None, question.id
            assert found.lines[1] <= held, (question.id, found.path, found.lines)


@needs_bundled_set
def test_the_committed_baselines_were_made_from_the_bundled_set() -> None:
    digest = set_digest(BUNDLED)

    for mode in check_retrieval.MODES:
        baseline = load_report(check_retrieval.baseline_path(check_retrieval.ROOT, mode))
        assert baseline.set_digest == digest, f'{mode}: run "{check_retrieval.UPDATE}"'


@needs_bundled_set
def test_every_folder_of_the_corpus_has_its_notice_and_its_licence() -> None:
    notices = (check_retrieval.ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    rows = set(re.findall(r"^\| `([^`/]+)/` \|", notices, re.MULTILINE))
    folders = [path for path in (BUNDLED / "corpus").iterdir() if path.is_dir()]

    assert folders
    for folder in folders:
        assert folder.name in rows, folder.name
        # SQLite's documentation is in the public domain.
        assert folder.name == "sqlite" or any(folder.glob("LICENSE*")), folder.name


def test_the_sdist_carries_the_notices_its_configuration_points_to() -> None:
    config = tomllib.loads((check_retrieval.ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    included = config["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]
    assert "THIRD_PARTY_NOTICES.md" in included
