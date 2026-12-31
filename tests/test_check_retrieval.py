"""tools/check_retrieval.py: the gate against the baseline, and the bundled set it scores."""

from collections import Counter
from pathlib import Path

import pytest

from karazhan import SearchResult, _attumen, _moroes
from karazhan._benchmarks import set_digest
from karazhan._chess import Question, load_golden, load_report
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

    def lossy(connection: _moroes.Connection, query: str, limit: int) -> list[SearchResult]:
        return [] if any(word in query for word in words) else search(connection, query, limit)

    monkeypatch.setattr(_attumen, "search", lossy)


def test_scores_equal_to_the_baseline_pass(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(root, "--update") == 0
    capsys.readouterr()

    assert run(root) == 0
    out = capsys.readouterr().out
    assert "keyword  ndcg_at_10    1.0000  1.0000     +0.0000" in out
    assert "overall  recall_at_10  1.0000  1.0000     +0.0000" in out
    assert "significantly" not in out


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
    assert check_retrieval.UPDATE in out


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
    out = capsys.readouterr().out
    assert "significantly better than the baseline" in out
    assert check_retrieval.UPDATE in out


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
