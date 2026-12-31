"""Chess Event, evaluation: golden questions, retrieval metrics and the comparison of two runs."""

import hashlib
import json
import math
import random
from collections.abc import Sequence, Set
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Self

from karazhan import _aran, _attumen, _moroes
from karazhan._attumen import SearchResult
from karazhan._errors import JSON_SCHEMA_VERSION, KarazhanError, printable, reason

DEPTH = 10  # how many results of a question are scored
METRICS = ("recall_at_5", "recall_at_10", "mrr_at_10", "ndcg_at_10")
DEFAULT_STRATUM = "default"
OVERALL = "overall"  # the label of all the questions together, so no stratum may take it
MAX_GRADE = 1000  # far above any judgement scale, and far below where the gain overflows a float
DECIMALS = 6  # of a metric in a document, and so of what a comparison can tell apart
RESAMPLES = 10_000  # of the bootstrap
_SCALE: int = 10**DECIMALS


@dataclass(frozen=True)
class Answer:
    """A passage that answers a question: a document, or some of its lines, and how well."""

    path: str
    source: str | None
    lines: tuple[int, int] | None
    grade: int


@dataclass(frozen=True)
class Question:
    """A golden question; no answer means the corpus holds none."""

    id: str
    text: str
    stratum: str
    answers: tuple[Answer, ...]


@dataclass(frozen=True)
class Golden:
    """The questions of a golden file and the SHA-256 of its bytes."""

    questions: tuple[Question, ...]
    digest: str


class Retriever(Protocol):
    """A way of searching that can be scored."""

    mode: str

    def retrieve(self, question: str, limit: int) -> Sequence[SearchResult]:
        """The best ``limit`` passages for a question, best first."""
        ...


class LexicalRetriever:
    """Attumen's search over an open tower."""

    mode = "lexical"

    def __init__(self, connection: _moroes.Connection) -> None:
        self._connection = connection

    def retrieve(self, question: str, limit: int) -> list[SearchResult]:
        return _attumen.search(self._connection, question, limit)


class VectorRetriever:
    """Shade of Aran's search over an open tower, with its vectors loaded."""

    mode = "vector"

    def __init__(self, connection: _moroes.Connection, vectors: _aran.Vectors) -> None:
        self._connection = connection
        self._vectors = vectors

    def retrieve(self, question: str, limit: int) -> list[SearchResult]:
        return self._vectors.nearest(self._connection, question, limit)


def read_bytes(path: Path) -> bytes:
    """The bytes of a file of an evaluation; a ``KarazhanError`` when it cannot be read."""
    try:
        return path.read_bytes()
    except OSError as error:
        raise KarazhanError(f"cannot read {printable(str(path))}: {reason(error)}") from error


def as_object(
    value: object, what: str, required: tuple[str, ...], optional: tuple[str, ...] = ()
) -> dict[str, object]:
    """``value`` as a JSON object with the required keys and no others but the optional ones."""
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object")
    for key in value:
        if key not in required and key not in optional:
            raise ValueError(f"unknown key {key!r} in {what}")
    for key in required:
        if key not in value:
            raise ValueError(f"{what} has no {key!r}")
    return value


def as_string(value: object, what: str) -> str:
    """``value`` as a string that is not empty."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"{what} must be a string that is not empty")
    return value


def _as_count(value: object, what: str, least: int, most: int | None = None) -> int:
    # Not isinstance: a JSON true is a Python int.
    if type(value) is not int or value < least or (most is not None and value > most):
        wanted = f"of at least {least}" if most is None else f"from {least} to {most}"
        raise ValueError(f"{what} must be a whole number {wanted}")
    return value


def _answer(value: object) -> Answer:
    row = as_object(value, "an answer", ("path",), ("source", "lines", "grade"))
    lines = None
    if "lines" in row:
        found = row["lines"]
        if not isinstance(found, list) or len(found) != 2:
            raise ValueError("'lines' must be a list of the first and the last line")
        first = _as_count(found[0], "the first line", 1)
        lines = (first, _as_count(found[1], "the last line", first))
    return Answer(
        path=as_string(row["path"], "'path'"),
        source=as_string(row["source"], "'source'") if "source" in row else None,
        lines=lines,
        grade=_as_count(row.get("grade", 1), "'grade'", 1, MAX_GRADE),
    )


def _question(value: object) -> Question:
    row = as_object(value, "a question", ("id", "question", "answers"), ("stratum",))
    answers = row["answers"]
    if not isinstance(answers, list):
        raise ValueError("'answers' must be a list")
    stratum = as_string(row.get("stratum", DEFAULT_STRATUM), "'stratum'")
    if stratum == OVERALL:
        raise ValueError(f"the stratum {OVERALL!r} is reserved for all the questions together")
    return Question(
        id=as_string(row["id"], "'id'"),
        text=as_string(row["question"], "'question'"),
        stratum=stratum,
        answers=tuple(map(_answer, answers)),
    )


def load_golden(path: Path) -> Golden:
    """Read a golden file: JSON Lines, one question a line, blank lines skipped.

    Anything it does not accept is a ``KarazhanError`` that names the file and the line.
    """
    data = read_bytes(path)
    shown = printable(str(path))
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        number = data.count(b"\n", 0, error.start) + 1
        raise KarazhanError(f"{shown}:{number}: not UTF-8") from error
    questions: dict[str, Question] = {}
    # Not splitlines: a JSON string may hold U+2028, which it would cut at.
    for number, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            question = _question(json.loads(line))
            if question.id in questions:
                raise ValueError(f"the id {question.id!r} is used twice")
        except json.JSONDecodeError as error:
            where = f"{shown}:{number}"
            raise KarazhanError(
                f"{where}: not JSON: {error.msg} at column {error.colno}"
            ) from error
        except (ValueError, RecursionError) as error:
            raise KarazhanError(f"{shown}:{number}: {error}") from error
        questions[question.id] = question
    if not questions:
        raise KarazhanError(f"{shown} holds no question")
    return Golden(tuple(questions.values()), hashlib.sha256(data).hexdigest())


def require_documents(
    questions: Sequence[Question], documents: Set[tuple[str, str]], absent: str
) -> None:
    """Raise unless every answer names a document of ``documents``, pairs of source and path.

    ``absent`` ends the message: what a missing document means to the caller, and the remedy.
    """
    paths = {path for _source, path in documents}
    missing: dict[tuple[str | None, str], None] = {}  # in order, each once
    for question in questions:
        for answer in question.answers:
            if answer.source is None:
                present = answer.path in paths
            else:
                present = (answer.source, answer.path) in documents
            if not present:
                missing[answer.source, answer.path] = None
    if not missing:
        return
    source, path = next(iter(missing))
    name = printable(path if source is None else f"{source}/{path}")
    more = f" (and {len(missing) - 1} more)" if len(missing) > 1 else ""
    raise KarazhanError(f"a golden answer names {name}{more}, {absent}")


def _rounded(value: float | None) -> float | None:
    return None if value is None else round(value, DECIMALS)


@dataclass(frozen=True)
class QuestionScore:
    """How one question did.

    ``answered`` says whether the set has an answer to it, ``returned`` how many results it got.
    The metrics are None for a question without an answer.
    """

    id: str
    stratum: str
    answered: bool
    returned: int
    recall_at_5: float | None
    recall_at_10: float | None
    mrr_at_10: float | None
    ndcg_at_10: float | None

    def _fields(self) -> dict[str, object]:
        return {
            "id": self.id,
            "stratum": self.stratum,
            "answered": self.answered,
            "returned": self.returned,
            **{metric: _rounded(getattr(self, metric)) for metric in METRICS},
        }


@dataclass(frozen=True)
class Scores:
    """The means of a group of questions.

    ``questions`` counts all of the group; the metrics are the means of those that have an answer,
    None when none has.
    """

    questions: int
    recall_at_5: float | None
    recall_at_10: float | None
    mrr_at_10: float | None
    ndcg_at_10: float | None

    def _fields(self) -> dict[str, object]:
        return {
            "questions": self.questions,
            **{metric: _rounded(getattr(self, metric)) for metric in METRICS},
        }


def _mean(questions: Sequence[QuestionScore], metric: str) -> float | None:
    values = [getattr(question, metric) for question in questions if question.answered]
    return math.fsum(values) / len(values) if values else None


def _scores(questions: Sequence[QuestionScore]) -> Scores:
    return Scores(
        questions=len(questions),
        recall_at_5=_mean(questions, "recall_at_5"),
        recall_at_10=_mean(questions, "recall_at_10"),
        mrr_at_10=_mean(questions, "mrr_at_10"),
        ndcg_at_10=_mean(questions, "ndcg_at_10"),
    )


def _by_stratum(questions: Sequence[QuestionScore]) -> dict[str, list[QuestionScore]]:
    """The questions of each stratum, the strata in the order they first appear."""
    groups: dict[str, list[QuestionScore]] = {}
    for question in questions:
        groups.setdefault(question.stratum, []).append(question)
    return groups


@dataclass(frozen=True)
class EvalReport:
    """The scores of one mode of search on one set; ``to_dict()`` is its ``--json`` document.

    ``set_version`` is None for a golden file, whose ``set_name`` is the file's name.
    ``set_digest`` is the SHA-256 of what was asked (and of a set's documents), ``fingerprint``
    what the tower was built with.
    """

    mode: str
    set_name: str
    set_version: str | None
    set_digest: str
    fingerprint: dict[str, object]
    questions: tuple[QuestionScore, ...]

    @property
    def overall(self) -> Scores:
        return _scores(self.questions)

    @property
    def strata(self) -> dict[str, Scores]:
        return {name: _scores(group) for name, group in _by_stratum(self.questions).items()}

    @property
    def no_answer(self) -> dict[str, int]:
        """The questions without an answer: how many, and how many of them returned nothing."""
        returned = [question.returned for question in self.questions if not question.answered]
        return {"questions": len(returned), "empty": returned.count(0)}

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": JSON_SCHEMA_VERSION,
            "mode": self.mode,
            "set": {
                "name": self.set_name,
                "version": self.set_version,
                "digest": self.set_digest,
            },
            "fingerprint": self.fingerprint,
            "overall": self.overall._fields(),
            "strata": {name: scores._fields() for name, scores in self.strata.items()},
            "no_answer": self.no_answer,
            "questions": [question._fields() for question in self.questions],
        }

    @classmethod
    def from_dict(cls, document: object) -> Self:
        """Read back what ``to_dict()`` wrote; its means are computed again from the questions.

        Keys it does not know are left aside. Anything that is not such a document, or has another
        ``schema_version``, is a ``KarazhanError``.
        """
        if not isinstance(document, dict) or "schema_version" not in document:
            raise KarazhanError("not an evaluation report: no JSON object with a schema_version")
        version = document["schema_version"]
        if version != JSON_SCHEMA_VERSION:
            raise KarazhanError(
                f"the evaluation report has schema_version {version!r}; this Karazhan reads"
                f" {JSON_SCHEMA_VERSION}"
            )
        try:
            about = _member(document, "set")
            named = _member(about, "version")
            fingerprint = _member(document, "fingerprint")
            rows = _member(document, "questions")
            if not isinstance(fingerprint, dict):
                raise ValueError("'fingerprint' must be an object")
            if not isinstance(rows, list):
                raise ValueError("'questions' must be a list")
            questions = tuple(map(_read_score, rows))
            if len({question.id for question in questions}) != len(questions):
                raise ValueError("a question id is used twice")
            return cls(
                mode=as_string(_member(document, "mode"), "'mode'"),
                set_name=as_string(_member(about, "name"), "the set's 'name'"),
                set_version=None if named is None else as_string(named, "the set's 'version'"),
                set_digest=as_string(_member(about, "digest"), "the set's 'digest'"),
                fingerprint=fingerprint,
                questions=questions,
            )
        except ValueError as error:
            raise KarazhanError(f"not an evaluation report: {error}") from error


def _member(value: object, key: str) -> object:
    if not isinstance(value, dict) or key not in value:
        raise ValueError(f"no {key!r}")
    return value[key]


def _read_score(row: object) -> QuestionScore:
    answered = _member(row, "answered")
    if not isinstance(answered, bool):
        raise ValueError("'answered' must be true or false")

    def metric(name: str) -> float | None:
        value = _member(row, name)
        if not answered and value is None:
            return None
        # A JSON true is a Python int, and NaN fails both comparisons.
        if (
            answered
            and isinstance(value, int | float)
            and not isinstance(value, bool)
            and 0 <= value <= 1
        ):
            return float(value)
        raise ValueError(f"{name!r} must be from 0 to 1, or null for a question without an answer")

    return QuestionScore(
        id=as_string(_member(row, "id"), "'id'"),
        stratum=as_string(_member(row, "stratum"), "'stratum'"),
        answered=answered,
        returned=_as_count(_member(row, "returned"), "'returned'", 0),
        recall_at_5=metric("recall_at_5"),
        recall_at_10=metric("recall_at_10"),
        mrr_at_10=metric("mrr_at_10"),
        ndcg_at_10=metric("ndcg_at_10"),
    )


def load_report(path: Path) -> EvalReport:
    """The report a ``--json`` document in a file holds, such as a baseline."""
    data = read_bytes(path)
    shown = printable(str(path))
    try:
        document = json.loads(data)  # detects UTF-16 too, which a shell redirect may write
    except (ValueError, RecursionError) as error:
        raise KarazhanError(f"{shown} is not an evaluation report: not JSON") from error
    try:
        return EvalReport.from_dict(document)
    except KarazhanError as error:
        raise KarazhanError(f"{shown}: {error}") from error


def _satisfies(result: SearchResult, answer: Answer) -> bool:
    if result.path != answer.path or answer.source not in (None, result.source):
        return False
    if answer.lines is None:
        return True
    first, last = answer.lines
    return result.start_line <= last and first <= result.end_line


def _gain(gains: Sequence[int]) -> float:
    """The discounted cumulative gain of the gains of ranks 1, 2, ..."""
    return math.fsum(gain / math.log2(rank + 1) for rank, gain in enumerate(gains, 1))


def _score(question: Question, results: Sequence[SearchResult]) -> QuestionScore:
    if not question.answers:
        return QuestionScore(
            question.id, question.stratum, False, len(results), None, None, None, None
        )
    found: dict[int, int] = {}  # an answer's index to the first rank that satisfies it
    gains = [0] * len(results)
    for rank, result in enumerate(results, 1):
        for index, answer in enumerate(question.answers):
            if index not in found and _satisfies(result, answer):
                found[index] = rank
                gains[rank - 1] += answer.grade
    ideal = sorted((answer.grade for answer in question.answers), reverse=True)[:DEPTH]
    total = len(question.answers)
    return QuestionScore(
        id=question.id,
        stratum=question.stratum,
        answered=True,
        returned=len(results),
        recall_at_5=sum(rank <= 5 for rank in found.values()) / total,
        recall_at_10=len(found) / total,
        mrr_at_10=1 / min(found.values()) if found else 0.0,
        # One passage can satisfy several answers, which the ideal ranking gives a rank each.
        ndcg_at_10=min(1.0, _gain(gains) / _gain(ideal)),
    )


def score(retriever: Retriever, questions: Sequence[Question]) -> tuple[QuestionScore, ...]:
    """Ask the retriever each question and score the first ``DEPTH`` results."""
    return tuple(
        _score(question, retriever.retrieve(question.text, DEPTH)[:DEPTH]) for question in questions
    )


@dataclass(frozen=True)
class Difference:
    """One metric of one group of questions in two runs.

    ``difference`` is the mean of the paired differences, after minus before; ``low`` and ``high``
    are its 95 % bootstrap interval.
    """

    before: float
    after: float
    difference: float
    low: float
    high: float

    @property
    def worse(self) -> bool:
        return self.high < 0

    @property
    def better(self) -> bool:
        return self.low > 0

    def _fields(self) -> dict[str, object]:
        return {
            name: round(getattr(self, name), DECIMALS)
            for name in ("before", "after", "difference", "low", "high")
        }


def _differences_fields(differences: dict[str, Difference]) -> dict[str, object]:
    return {metric: difference._fields() for metric, difference in differences.items()}


@dataclass(frozen=True)
class EvalComparison:
    """Two runs of one set, metric by metric, overall and per stratum.

    Only questions with an answer are compared: a stratum without one is not listed, and
    ``overall`` is empty when the set has none.
    """

    overall: dict[str, Difference]
    strata: dict[str, dict[str, Difference]]

    def _fields(self) -> dict[str, object]:
        return {
            "overall": _differences_fields(self.overall),
            "strata": {name: _differences_fields(found) for name, found in self.strata.items()},
        }

    def to_dict(self) -> dict[str, object]:
        return {"schema_version": JSON_SCHEMA_VERSION, **self._fields()}


def _units(value: float) -> int:
    """A metric as a whole number of its last decimal, as a document holds it.

    A run read back from its document and the same run in memory then differ by exactly nothing,
    and the sums of the bootstrap are exact on every platform and Python version.
    """
    return round(round(value, DECIMALS) * _SCALE)


def _intervals(columns: Sequence[Sequence[int]]) -> list[tuple[int, int]]:
    """The 95 % percentile bootstrap interval of the sum of each column of paired differences.

    The columns have one length, and each resample draws its indices once, for all of them.
    """
    if not any(map(any, columns)):
        return [(0, 0)] * len(columns)
    count = len(columns[0])
    # Only random() is guaranteed to give the same sequence in every Python version.
    draw = random.Random(0).random  # noqa: S311 - a seeded bootstrap, not a secret
    sums: list[list[int]] = [[] for _ in columns]
    for _ in range(RESAMPLES):
        picked = [int(draw() * count) for _ in range(count)]
        for column, found in zip(columns, sums, strict=True):
            found.append(sum(map(column.__getitem__, picked)))
    low = RESAMPLES * 25 // 1000  # 2.5 % of the resamples lie below it, and as many above the high
    for found in sums:
        found.sort()
    return [(found[low], found[-low - 1]) for found in sums]


def _differences(pairs: Sequence[tuple[QuestionScore, QuestionScore]]) -> dict[str, Difference]:
    """Each metric over pairs of one question's scores, before and after; none without a pair."""
    if not pairs:
        return {}
    before = [[_units(getattr(old, metric)) for old, _ in pairs] for metric in METRICS]
    after = [[_units(getattr(new, metric)) for _, new in pairs] for metric in METRICS]
    deltas = [
        [new - old for old, new in zip(*columns, strict=True)]
        for columns in zip(before, after, strict=True)
    ]
    scale = len(pairs) * _SCALE
    return {
        metric: Difference(
            before=sum(old) / scale,
            after=sum(new) / scale,
            difference=sum(delta) / scale,
            low=low / scale,
            high=high / scale,
        )
        for metric, old, new, delta, (low, high) in zip(
            METRICS, before, after, deltas, _intervals(deltas), strict=True
        )
    }


def compare(before: EvalReport, after: EvalReport) -> EvalComparison:
    """Compare two runs of one set question by question: what ``after`` gained or lost.

    Each difference comes with a 95 % percentile bootstrap interval of 10,000 resamples with a
    fixed seed, so the same two reports always compare the same. Reports of different sets (by
    their digest or their questions) are a ``KarazhanError``.
    """
    if before.set_digest != after.set_digest:
        raise KarazhanError(
            "the reports are of different sets (their digests differ), so their scores cannot be"
            " compared"
        )
    earlier = {question.id: question for question in before.questions}
    if len(before.questions) != len(after.questions) or any(
        question.id not in earlier or earlier[question.id].answered != question.answered
        for question in after.questions
    ):
        raise KarazhanError(
            "the reports do not hold the same questions, so their scores cannot be compared"
        )
    answered = [question for question in after.questions if question.answered]

    def over(questions: Sequence[QuestionScore]) -> dict[str, Difference]:
        return _differences([(earlier[question.id], question) for question in questions])

    return EvalComparison(
        overall=over(answered),
        strata={name: over(group) for name, group in _by_stratum(answered).items()},
    )
