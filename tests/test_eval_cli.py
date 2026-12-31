"""The command line of the evaluation: ``karazhan eval`` and ``karazhan eval pull``."""

import json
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
    beir_zip,
    fake_benchmark,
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


TABLE = """\
stratum  questions  recall@5  recall@10  mrr@10  ndcg@10
keyword          2     1.000      1.000   1.000    1.000
natural          1     1.000      1.000   1.000    1.000
none             1         -          -       -        -
all              4     1.000      1.000   1.000    1.000
no answer: 1 question, 1 returned nothing
"""


def test_the_tower_is_scored_with_a_golden_file_as_a_table(here: Path) -> None:
    result = run("eval", "--golden", "golden.jsonl")

    assert result.exit_code == 0
    assert result.stdout == f"golden.jsonl, lexical search\n{TABLE}"
    assert result.stderr == ""


def test_a_set_is_scored_and_names_its_version(here: Path) -> None:
    result = run("eval", "--set", "set")

    assert result.exit_code == 0
    assert result.stdout == f"small 2, lexical search\n{TABLE}"


def test_one_stratum_gets_no_row_of_its_own_and_no_line_without_such_questions(
    here: Path,
) -> None:
    write_golden(here / "one.jsonl", QUESTIONS[:2])

    result = run("eval", "--golden", "one.jsonl")

    rows = result.stdout.splitlines()
    assert [row.split()[0] for row in rows] == ["one.jsonl,", "stratum", "all"]


def test_the_json_document_is_the_report(here: Path) -> None:
    result = run("eval", "--golden", "golden.jsonl", "--json")

    with Tower.open() as tower:
        report = tower.evaluate("golden.jsonl")
    document = json.loads(result.stdout)
    assert document == report.to_dict()
    assert list(document) == [
        "schema_version",
        "mode",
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
        ["all", "recall@5"],
        ["all", "recall@10"],
        ["all", "mrr@10"],
        ["all", "ndcg@10"],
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
