"""Chess Event: the golden file, the metrics, the report and the comparison of two runs."""

import json
import math
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from karazhan import (
    EvalReport,
    KarazhanError,
    QuestionScore,
    SearchResult,
    Tower,
    _attumen,
    _moroes,
    compare,
)
from karazhan._chess import Answer, Question, load_golden, load_report, score
from tests._git import write_files
from tests._sets import CORPUS, QUESTIONS, answer, question, write_golden


def result(path: str, start: int = 1, end: int = 5, source: str = "docs") -> SearchResult:
    return SearchResult(
        source=source,
        path=path,
        title="",
        heading_path=(),
        start_line=start,
        end_line=end,
        text="",
        snippet="",
        score=1.0,
        content_hash="",
        synced_at="",
        revision=None,
        revision_dirty=None,
    )


class Fixed:
    """A retriever that answers every question with the same list."""

    mode = "fixed"

    def __init__(self, *results: SearchResult) -> None:
        self.results = results

    def retrieve(self, question: str, limit: int) -> Sequence[SearchResult]:
        return self.results


def wanted(
    path: str, lines: tuple[int, int] | None = None, grade: int = 1, source: str | None = None
) -> Answer:
    return Answer(path=path, source=source, lines=lines, grade=grade)


def scored(answers: Sequence[Answer], *results: SearchResult) -> QuestionScore:
    [found] = score(Fixed(*results), [Question("q", "text", "all", tuple(answers))])
    return found


def test_metrics_of_a_graded_question_with_a_duplicate_and_a_miss() -> None:
    answers = [wanted("a.md", (3, 4)), wanted("b.md", (15, 30), grade=2), wanted("c.md")]

    found = scored(answers, result("a.md", 1, 5), result("a.md", 1, 5), result("b.md", 10, 20))

    # a is credited at rank 1 and not again at rank 2; b, of grade 2, at rank 3; c never.
    dcg = 1 / math.log2(2) + 2 / math.log2(4)
    ideal = 2 / math.log2(2) + 1 / math.log2(3) + 1 / math.log2(4)
    assert (found.recall_at_5, found.recall_at_10, found.mrr_at_10) == (2 / 3, 2 / 3, 1.0)
    assert found.ndcg_at_10 == pytest.approx(dcg / ideal)
    assert (found.answered, found.returned) == (True, 3)


def test_an_answer_below_rank_five_counts_for_ten_only() -> None:
    misses = [result(f"{number}.md") for number in range(6)]

    found = scored([wanted("a.md")], *misses, result("a.md"))

    assert (found.recall_at_5, found.recall_at_10, found.mrr_at_10) == (0.0, 1.0, 1 / 7)
    assert found.ndcg_at_10 == pytest.approx(1 / math.log2(8))


def test_only_the_first_ten_results_are_scored() -> None:
    misses = [result(f"{number}.md") for number in range(10)]

    found = scored([wanted("a.md")], *misses, result("a.md"))

    assert (found.recall_at_10, found.mrr_at_10, found.ndcg_at_10) == (0.0, 0.0, 0.0)
    assert found.returned == 10


def test_one_passage_that_holds_two_answers_does_not_lift_ndcg_past_one() -> None:
    answers = [wanted("a.md", (1, 2)), wanted("a.md", (4, 5))]

    found = scored(answers, result("a.md", 1, 5))

    assert (found.recall_at_5, found.ndcg_at_10) == (1.0, 1.0)


@pytest.mark.parametrize(
    ("wants", "satisfied"),
    [
        (wanted("a.md"), True),
        (wanted("a.md", (9, 10)), True),  # overlaps by the passage's last line
        (wanted("a.md", (1, 5)), True),  # and by its first
        (wanted("a.md", (10, 12)), False),
        (wanted("a.md", (1, 4)), False),
        (wanted("A.md"), False),
        (wanted("a.md", source="docs"), True),
        (wanted("a.md", source="other"), False),
    ],
)
def test_a_result_satisfies_an_answer_by_path_source_and_overlapping_lines(
    wants: Answer, satisfied: bool
) -> None:
    assert scored([wants], result("a.md", 5, 9)).recall_at_5 == float(satisfied)


def test_a_question_without_an_answer_records_only_whether_nothing_came_back() -> None:
    found = scored([])
    noisy = scored([], result("a.md"))

    assert (found.answered, found.returned, noisy.returned) == (False, 0, 1)
    assert found.recall_at_5 is found.mrr_at_10 is found.ndcg_at_10 is None


def test_a_golden_file_reads_its_defaults_and_skips_blank_lines(tmp_path: Path) -> None:
    path = tmp_path / "golden.jsonl"
    line = {"id": "q", "question": "a\u2028b", "answers": [answer("a.md")]}
    path.write_bytes(b"\xef\xbb\xbf\n" + json.dumps(line, ensure_ascii=False).encode() + b"\r\n\n")

    loaded = load_golden(path)

    [found] = loaded.questions
    assert found == Question("q", "a\u2028b", "default", (wanted("a.md"),))
    assert len(loaded.digest) == 64


GOOD = json.dumps(question("one", "text"))


def with_answer(**extra: object) -> str:
    return json.dumps(question("two", "text", answer("a.md", **extra)))


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("{nope", "not JSON"),
        ("[1]", "a question must be an object"),
        ('{"id": "a", "question": "b"}', "a question has no 'answers'"),
        ('{"id": "a", "question": "b", "answers": [], "note": 1}', "unknown key 'note'"),
        ('{"id": "", "question": "b", "answers": []}', "'id' must be a string"),
        ('{"id": "a", "question": 3, "answers": []}', "'question' must be a string"),
        ('{"id": "a", "question": "b", "answers": {}}', "'answers' must be a list"),
        ('{"id": "a", "question": "b", "answers": [], "stratum": null}', "'stratum'"),
        ('{"id": "a", "question": "b", "answers": ["a.md"]}', "an answer must be an object"),
        ('{"id": "a", "question": "b", "answers": [{}]}', "an answer has no 'path'"),
        (with_answer(page=1), "unknown key 'page' in an answer"),
        (with_answer(source=""), "'source' must be a string"),
        (with_answer(lines=[1]), "'lines' must be a list"),
        (with_answer(lines=[0, 2]), "the first line must be a whole number of at least 1"),
        (with_answer(lines=[3, 2]), "the last line must be a whole number of at least 3"),
        (with_answer(grade=0), "'grade' must be a whole number from 1 to 1000"),
        (with_answer(grade=1001), "'grade' must be a whole number from 1 to 1000"),
        (with_answer(grade=10**400), "'grade' must be a whole number from 1 to 1000"),
        (
            '{"id": "a", "question": "b", "answers": [], "stratum": "overall"}',
            "the stratum 'overall' is reserved",
        ),
        (with_answer(grade=True), "'grade' must be a whole number"),
        (with_answer(grade=1.5), "'grade' must be a whole number"),
        (GOOD, "the id 'one' is used twice"),
    ],
)
def test_a_golden_line_that_is_not_accepted_names_the_file_and_the_line(
    tmp_path: Path, line: str, message: str
) -> None:
    path = tmp_path / "golden.jsonl"
    write_files(tmp_path, {path.name: f"{GOOD}\n\n{line}\n"})

    with pytest.raises(KarazhanError) as caught:
        load_golden(path)

    assert str(caught.value).startswith(f"{path}:3: ")
    assert message in str(caught.value)


@pytest.mark.parametrize(
    ("content", "message"),
    [(b"", "holds no question"), (b"\n \n", "holds no question"), (b"{}\n\xff\n", ":2: not UTF-8")],
)
def test_a_golden_file_with_nothing_to_ask_is_refused(
    tmp_path: Path, content: bytes, message: str
) -> None:
    path = tmp_path / "golden.jsonl"
    path.write_bytes(content)

    with pytest.raises(KarazhanError, match=message):
        load_golden(path)


def test_a_golden_file_that_is_not_there_is_a_karazhan_error(tmp_path: Path) -> None:
    with pytest.raises(KarazhanError, match="cannot read"):
        load_golden(tmp_path / "none.jsonl")


@pytest.fixture
def tower(tmp_path: Path) -> Tower:
    """A tower with the small corpus synced as the source ``docs``."""
    write_files(tmp_path / "docs", CORPUS)
    built = Tower.create(tmp_path)
    built.add_source(tmp_path / "docs")
    built.sync()
    return built


def test_a_tower_is_scored_with_a_golden_file(tower: Tower, tmp_path: Path) -> None:
    path = write_golden(tmp_path / "golden.jsonl", QUESTIONS)

    with tower:
        report = tower.evaluate(path)
        fingerprint = tower.status().fingerprint

    assert (report.mode, report.set_name, report.set_version) == ("lexical", "golden.jsonl", None)
    assert report.fingerprint == fingerprint
    assert report.overall.questions == 4
    assert report.overall.recall_at_5 == report.overall.ndcg_at_10 == 1.0
    assert list(report.strata) == ["keyword", "natural", "none"]
    assert report.strata["keyword"].questions == 2
    assert report.strata["none"].recall_at_10 is None
    assert report.no_answer == {"questions": 1, "empty": 1}


def test_an_answer_that_names_no_document_is_an_error_not_a_bad_score(
    tower: Tower, tmp_path: Path
) -> None:
    path = write_golden(
        tmp_path / "golden.jsonl",
        [
            question("one", "otter", answer("animals.md", source="docs")),
            question("two", "otter", answer("animals.md", source="notes"), answer("gone.md")),
            question("three", "otter", answer("gone.md")),
        ],
    )

    with (
        tower,
        pytest.raises(KarazhanError, match=r"names notes/animals\.md \(and 1 more\)") as caught,
    ):
        tower.evaluate(path)
    assert str(caught.value).endswith('check the path, or run "karazhan sync"')


def test_a_sync_during_an_evaluation_does_not_show_in_its_report(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write_golden(tmp_path / "golden.jsonl", QUESTIONS)
    search = _attumen.search
    removed: list[int] = []

    def search_then_sync(
        connection: _moroes.Connection, query: str, limit: int, filters: _moroes.Filters
    ) -> list[_moroes.Hit]:
        found = search(connection, query, limit, filters)
        if not removed:  # after the first question, another writer takes a later one's answer away
            (tmp_path / "docs" / "tools.txt").unlink()
            with Tower.open(tmp_path) as other:
                removed.append(other.sync().removed)
        return found

    monkeypatch.setattr(_attumen, "search", search_then_sync)

    with tower:
        report = tower.evaluate(path)

    assert removed == [1]
    assert report.overall.recall_at_5 == 1.0


def report_of(*values: float | None, stratum: str = "all", digest: str = "d") -> EvalReport:
    """A report whose questions have these values for every metric; None has no answer."""
    questions = tuple(
        QuestionScore(f"q{number}", stratum, value is not None, 1, value, value, value, value)
        for number, value in enumerate(values)
    )
    return EvalReport("lexical", "set", "1", digest, {"chunker": None}, questions)


def test_a_report_reads_back_from_its_document(tmp_path: Path) -> None:
    report = report_of(1 / 3, None, 1.0)
    document = report.to_dict()
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({**document, "comparison": {}}), encoding="utf-16")

    read = load_report(path)

    assert read.to_dict() == document
    assert document["overall"] == {
        "questions": 3,
        "recall_at_5": 0.666667,
        "recall_at_10": 0.666667,
        "mrr_at_10": 0.666667,
        "ndcg_at_10": 0.666667,
    }
    assert read.questions[0].recall_at_5 == 0.333333


def changed(**changes: object) -> dict[str, object]:
    return {**report_of(0.5).to_dict(), **changes}


def changed_question(**changes: object) -> dict[str, object]:
    row: dict[str, object] = report_of(0.5).questions[0]._fields()
    return changed(questions=[{**row, **changes}])


@pytest.mark.parametrize(
    "document",
    [
        [],
        {},
        changed(schema_version=2),
        changed(set={"name": "x", "version": None}),
        changed(mode=None),
        changed(fingerprint=[]),
        changed(questions={}),
        changed(questions=["q0"]),
        changed(questions=report_of(0.5).to_dict()["questions"] * 2),  # type: ignore[operator]
        changed_question(answered="yes"),
        changed_question(recall_at_5=1.5),
        changed_question(ndcg_at_10=None),
        changed_question(mrr_at_10=float("nan")),
        changed_question(returned=-1),
    ],
)
def test_what_is_not_a_report_is_refused(document: object) -> None:
    with pytest.raises(KarazhanError, match="evaluation report"):
        EvalReport.from_dict(document)


@pytest.mark.parametrize("content", ["nope", '{"schema_version": 9}'])
def test_a_baseline_file_that_is_no_report_names_itself(tmp_path: Path, content: str) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(KarazhanError, match=r"baseline\.json"):
        load_report(path)


def test_a_run_compared_with_its_own_document_differs_by_exactly_nothing() -> None:
    report = report_of(1 / 3, 1 / 7, 2 / 3, None)

    found = compare(EvalReport.from_dict(report.to_dict()), report)

    for difference in [*found.overall.values(), *found.strata["all"].values()]:
        assert (difference.difference, difference.low, difference.high) == (0.0, 0.0, 0.0)
        assert not difference.worse
        assert not difference.better


def test_a_gain_on_every_question_is_significant_and_its_reverse_is_a_loss() -> None:
    before, after = report_of(*[0.0, 0.5] * 10), report_of(*[0.5, 1.0] * 10)

    gain = compare(before, after).overall["ndcg_at_10"]
    loss = compare(after, before).overall["ndcg_at_10"]

    assert (gain.before, gain.after, gain.difference) == (0.25, 0.75, 0.5)
    assert (gain.low, gain.high, gain.better, gain.worse) == (0.5, 0.5, True, False)
    assert (loss.difference, loss.worse, loss.better) == (-0.5, True, False)


def test_a_change_that_goes_both_ways_is_not_significant_and_is_the_same_each_time() -> None:
    before, after = report_of(*[0.0, 1.0] * 10, 0.0), report_of(*[1.0, 0.0] * 10, 1.0)

    first = compare(before, after)
    difference = first.overall["mrr_at_10"]

    assert difference.difference == pytest.approx(1 / 21)
    assert difference.low < 0 < difference.high
    assert not difference.worse
    assert not difference.better
    assert compare(before, after) == first
    assert first.to_dict()["schema_version"] == 1


def test_each_stratum_is_compared_on_its_own_questions() -> None:
    def two_strata(first: float, second: float) -> EvalReport:
        low, high = report_of(first, first).questions, report_of(second, second).questions
        renamed = tuple(replace(q, id=f"b{q.id}", stratum="b") for q in high)
        return replace(report_of(), questions=(*low, *renamed, *none))

    none = (QuestionScore("n", "none", False, 0, None, None, None, None),)

    found = compare(two_strata(0.0, 1.0), two_strata(1.0, 1.0))

    assert list(found.strata) == ["all", "b"]  # a stratum without an answer is not listed
    assert found.strata["all"]["recall_at_5"].difference == 1.0
    assert found.strata["b"]["recall_at_5"].difference == 0.0
    assert found.overall["recall_at_5"].difference == 0.5


def test_a_set_without_any_answer_has_nothing_to_compare() -> None:
    assert compare(report_of(None), report_of(None)).overall == {}


@pytest.mark.parametrize(
    "other",
    [
        report_of(0.5, 0.5, digest="e"),
        report_of(0.5),
        report_of(0.5, None),
        replace(
            report_of(0.5, 0.5),
            questions=tuple(replace(q, id="x" + q.id) for q in report_of(0.5, 0.5).questions),
        ),
    ],
)
def test_reports_of_different_sets_or_questions_are_not_compared(other: EvalReport) -> None:
    with pytest.raises(KarazhanError, match="cannot be compared"):
        compare(report_of(0.5, 0.5), other)
