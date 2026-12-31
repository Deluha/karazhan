"""The command line of the evaluation: ``karazhan eval`` and ``karazhan eval pull``."""

import json
import re
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from karazhan import Tower
from karazhan._benchmarks import benchmark_directory
from karazhan._cli import main
from tests._git import write_files
from tests._sets import (
    CORPUS,
    QUESTIONS,
    answer,
    beir_zip,
    fake_benchmark,
    question,
    serving,
    write_golden,
    write_set,
)


def run(*args: str) -> Result:
    return CliRunner().invoke(main, list(args))


@pytest.fixture
def here(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder with a synced tower, a golden file and a set, and a cache of its own."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KARAZHAN_CACHE", str(tmp_path / "cache"))
    write_files(tmp_path / "docs", CORPUS)
    with Tower.create(tmp_path) as tower:
        tower.add_source(tmp_path / "docs")
        tower.sync()
    write_golden(tmp_path / "golden.jsonl", QUESTIONS)
    write_set(tmp_path / "set")
    return tmp_path


def table(result: Result) -> str:
    """The output after its title and the fingerprint line."""
    _title, built, rest = result.stdout.split("\n", 2)
    assert re.fullmatch("fingerprint [0-9a-f]{12}", built)
    return rest


TABLE = """\
stratum  questions  recall@5  recall@10  mrr@10  ndcg@10
keyword          2     1.000      1.000   1.000    1.000
natural          1     1.000      1.000   1.000    1.000
none             1         -          -       -        -
overall          4     1.000      1.000   1.000    1.000
no answer: 1 question, 1 returned nothing
"""


def test_the_tower_is_scored_with_a_golden_file_as_a_table(here: Path) -> None:
    result = run("eval", "--golden", "golden.jsonl")

    assert result.exit_code == 0
    assert result.stdout.startswith("golden.jsonl, lexical search\n")
    assert table(result) == TABLE
    assert result.stderr == ""


def test_a_set_is_scored_and_names_its_version(here: Path) -> None:
    result = run("eval", "--set", "set")

    assert result.exit_code == 0
    assert result.stdout.startswith("small 2, lexical search\n")
    assert table(result) == TABLE


def test_one_stratum_gets_no_row_of_its_own_and_no_line_without_such_questions(
    here: Path,
) -> None:
    write_golden(here / "one.jsonl", QUESTIONS[:2])

    result = run("eval", "--golden", "one.jsonl")

    rows = result.stdout.splitlines()
    assert [row.split()[0] for row in rows] == ["one.jsonl,", "fingerprint", "stratum", "overall"]


def test_the_overall_row_is_not_the_row_of_the_default_stratum(here: Path) -> None:
    mixed = [
        question("river", "otter river", answer("animals.md")),
        question("acorn", "oak acorns", answer("trees.md"), stratum="keyword"),
    ]
    write_golden(here / "mixed.jsonl", mixed)
    write_files(here, {"base.json": run("eval", "--golden", "mixed.jsonl", "--json").stdout})

    result = run("eval", "--golden", "mixed.jsonl", "--baseline", "base.json")

    scored, compared = (part.splitlines() for part in table(result).split("\n\n"))
    assert [row.split()[0] for row in scored[1:]] == ["default", "keyword", "overall"]
    assert [row.split()[0] for row in compared[1:]] == ["default", "keyword"] + ["overall"] * 4


def test_a_baseline_with_nothing_to_compare_is_told_in_a_line(here: Path) -> None:
    write_golden(here / "none.jsonl", [QUESTIONS[-1]])
    write_files(here, {"base.json": run("eval", "--golden", "none.jsonl", "--json").stdout})

    result = run("eval", "--golden", "none.jsonl", "--baseline", "base.json")

    assert result.exit_code == 0
    assert result.stdout.endswith(
        "returned nothing\n\nnothing to compare: no question has an answer\n"
    )


def test_a_baseline_of_a_tower_built_another_way_is_noted_and_compared(here: Path) -> None:
    document = json.loads(run("eval", "--golden", "golden.jsonl", "--json").stdout)
    same = run("eval", "--golden", "golden.jsonl")
    document["fingerprint"]["chunker"] = {"version": 0}
    del document["fingerprint"]["tokenizer"]
    write_files(here, {"base.json": json.dumps(document)})

    result = run("eval", "--golden", "golden.jsonl", "--baseline", "base.json")

    assert result.exit_code == 0
    note, header = result.stdout.split("\n\n")[1].splitlines()[:2]
    assert note == "note: the baseline's fingerprint differs from this one in chunker, tokenizer"
    assert header.split()[0] == "stratum"
    # The line under the title is the tower's, not the baseline's.
    assert result.stdout.splitlines()[1] == same.stdout.splitlines()[1]


def test_an_answer_that_the_corpus_of_a_set_lacks_has_no_sync_to_run(here: Path) -> None:
    write_set(here / "lacking", [question("gone", "otter", answer("gone.md"))])

    result = run("eval", "--set", "lacking")

    assert result.exit_code == 1
    assert result.stderr == (
        "karazhan: a golden answer names gone.md, which corpus/ does not hold as an indexed"
        " document; check the path\n"
    )


def test_the_json_document_is_the_report(here: Path) -> None:
    result = run("eval", "--golden", "golden.jsonl", "--json")

    with Tower.open() as tower:
        report = tower.evaluate("golden.jsonl")
    document = json.loads(result.stdout)
    assert document == report.to_dict()
    assert list(document) == [
        "schema_version",
        "mode",
        "reranker",
        "set",
        "fingerprint",
        "overall",
        "strata",
        "no_answer",
        "questions",
    ]
    assert document["set"]["version"] is None
    assert document["no_answer"] == {"questions": 1, "empty": 1}


def test_a_baseline_adds_the_comparison(here: Path) -> None:
    write_files(here, {"base.json": run("eval", "--set", "set", "--json").stdout})

    result = run("eval", "--set", "set", "--baseline", "base.json")
    document = json.loads(run("eval", "--set", "set", "--baseline", "base.json", "--json").stdout)

    assert result.exit_code == 0
    second = result.stdout.split("\n\n")[1].splitlines()
    assert second[0].split() == [
        "stratum",
        "metric",
        "before",
        "after",
        "difference",
        "95%",
        "interval",
        "verdict",
    ]
    assert [line.split()[:2] for line in second[1:]] == [
        ["keyword", "ndcg@10"],
        ["natural", "ndcg@10"],
        ["overall", "recall@5"],
        ["overall", "recall@10"],
        ["overall", "mrr@10"],
        ["overall", "ndcg@10"],
    ]
    assert second[-1].endswith("+0.000  +0.000 to +0.000  no significant change")
    assert document["comparison"]["overall"]["ndcg_at_10"]["difference"] == 0.0
    assert list(document["comparison"]["strata"]) == ["keyword", "natural"]


@pytest.mark.parametrize(("before", "verdict"), [(0.0, "better"), (1.0, "no significant change")])
def test_a_verdict_follows_the_interval(before: float, verdict: str, here: Path) -> None:
    document = json.loads(run("eval", "--golden", "golden.jsonl", "--json").stdout)
    for row in document["questions"]:
        if row["answered"]:
            row["ndcg_at_10"] = before
    write_files(here, {"base.json": json.dumps(document)})

    result = run("eval", "--golden", "golden.jsonl", "--baseline", "base.json")

    assert result.exit_code == 0
    assert result.stdout.splitlines()[-1].endswith(verdict)


def test_a_worse_score_is_named_and_still_exits_0(here: Path) -> None:
    write_files(here, {"base.json": run("eval", "--golden", "golden.jsonl", "--json").stdout})
    write_files(here / "docs", dict.fromkeys(CORPUS, "nothing to find\n"))
    with Tower.open() as tower:
        tower.sync()

    result = run("eval", "--golden", "golden.jsonl", "--baseline", "base.json")

    assert result.exit_code == 0
    assert result.stdout.splitlines()[-1].endswith("-1.000  -1.000 to -1.000  worse")


def test_a_baseline_of_other_questions_is_refused(here: Path) -> None:
    write_files(here, {"base.json": run("eval", "--set", "set", "--json").stdout})

    result = run("eval", "--golden", "golden.jsonl", "--baseline", "base.json")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "cannot be compared" in result.stderr


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["eval"], "--golden FILE or --set SET"),
        (["eval", "--golden", "g", "--set", "s"], "not both"),
        (["eval", "--set", "set", "--tower", "."], "--tower does not go with --set"),
        (["eval", "--json", "pull", "scifact"], 'do not go before "pull"'),
        (["eval", "--golden", "g", "pull", "scifact"], 'do not go before "pull"'),
        (["eval", "pull", "msmarco"], "'msmarco' is not one of"),
        (["eval", "pull", "scifact", "--tower", "."], "No such option"),
    ],
)
def test_usage_errors_exit_2(arguments: list[str], message: str, here: Path) -> None:
    result = run(*arguments)

    assert result.exit_code == 2
    assert message in result.stderr


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--golden", "none.jsonl"], "karazhan: cannot read none.jsonl"),
        (["--set", "scifact"], 'run "karazhan eval pull scifact"'),
        (["--set", "set", "--baseline", "none.json"], "karazhan: cannot read none.json"),
    ],
)
def test_a_failure_is_one_line_and_exit_1(arguments: list[str], message: str, here: Path) -> None:
    result = run("eval", *arguments)

    assert result.exit_code == 1
    assert message in result.stderr
    assert result.stderr.count("\n") == 1


def test_pull_names_the_licence_first_and_downloads_once(
    here: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = beir_zip()
    with serving({"scifact.zip": content}, monkeypatch) as url:
        fake = fake_benchmark(monkeypatch, url, content)
        first = run("eval", "pull", "scifact")
        again = run("eval", "pull", "scifact")
        document = json.loads(run("eval", "pull", "scifact", "--json").stdout)

    path = benchmark_directory(fake)
    assert first.exit_code == again.exit_code == 0
    assert first.stdout == again.stdout == f"{path}\n"
    assert first.stderr.splitlines() == [
        f"karazhan: scifact licence: {fake.license} ({fake.homepage})",
        f"karazhan: downloading {fake.url}",
    ]
    assert again.stderr == "karazhan: scifact is already there; nothing was downloaded\n"
    assert document == {
        "schema_version": 1,
        "name": "scifact",
        "version": "1",
        "license": fake.license,
        "homepage": fake.homepage,
        "path": str(path),
        "downloaded": False,
    }
    assert run("eval", "--set", "scifact").stdout.startswith("scifact 1, lexical search\n")


@pytest.mark.parametrize("obstacle", ["a half-made set", "a file for the cache"])
def test_pull_announces_no_download_that_cannot_start(obstacle: str, here: Path) -> None:
    if obstacle == "a half-made set":
        write_files(here / "cache" / "benchmarks" / "scifact-1", {"set.json": "{}"})
    else:
        write_files(here, {"cache": "a file, not a folder"})

    result = run("eval", "pull", "scifact")

    assert result.exit_code == 1
    assert result.stderr.count("\n") == 1
    assert "downloading" not in result.stderr
    assert "licence" not in result.stderr
