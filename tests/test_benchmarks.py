"""Evaluation sets: a folder scored in a tower of its own, and benchmarks pulled into the cache."""

import hashlib
import json
import re
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest

from karazhan import KarazhanError, evaluate_set, pull_benchmark
from karazhan._benchmarks import BENCHMARKS, benchmark_directory, set_digest
from tests._git import write_files
from tests._sets import (
    BEIR_DOCUMENTS,
    BEIR_QRELS,
    BEIR_QUERIES,
    beir_zip,
    fake_benchmark,
    serving,
    write_set,
)


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "cache"
    monkeypatch.setenv("KARAZHAN_CACHE", str(directory))
    return directory


def pulled_names(cache: Path) -> list[str]:
    folder = cache / "benchmarks"
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def test_a_set_is_scored_in_a_tower_of_its_own_that_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = write_set(tmp_path / "set")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    before = sorted(directory.rglob("*"))

    report = evaluate_set(directory)

    assert (report.set_name, report.set_version, report.mode) == ("small", "2", "lexical")
    assert report.overall.recall_at_5 == 1.0
    assert report.no_answer == {"questions": 1, "empty": 1}
    assert report.fingerprint["tokenizer"]
    assert sorted(directory.rglob("*")) == before
    assert list(scratch.iterdir()) == []


def test_the_digest_covers_the_set_and_nothing_beside_it(tmp_path: Path) -> None:
    directory = write_set(tmp_path / "set", corpus={"b/c.md": "c\n", "a.md": "a\n"})
    names = ["corpus/a.md", "corpus/b/c.md", "questions.jsonl", "set.json"]
    expected = hashlib.sha256(
        "".join(
            f"{name}\0{hashlib.sha256((directory / name).read_bytes()).hexdigest()}\n"
            for name in names
        ).encode()
    ).hexdigest()

    write_files(directory, {"baseline.json": "{}"})
    assert set_digest(directory) == expected

    write_files(directory, {"corpus/a.md": "changed\n"})
    assert set_digest(directory) != expected


def test_a_bare_name_that_is_a_set_folder_is_that_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_set(tmp_path / "scifact")
    monkeypatch.chdir(tmp_path)

    assert evaluate_set("scifact").set_name == "small"


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        ('{"name": "x", "version": "1"}', "set.json has no 'license'"),
        ('{"name": "x", "version": 1, "license": "MIT"}', "'version' must be a string"),
        ('{"name": "x", "version": "1", "license": "MIT", "more": 1}', "unknown key 'more'"),
        ("[]", "set.json must be an object"),
        ("{", "set.json"),
    ],
)
def test_a_set_json_that_is_not_accepted_is_refused(
    tmp_path: Path, manifest: str, message: str
) -> None:
    directory = write_set(tmp_path / "set")
    write_files(directory, {"set.json": manifest})

    with pytest.raises(KarazhanError, match=message):
        evaluate_set(directory)


def test_a_set_without_a_corpus_is_refused(tmp_path: Path) -> None:
    directory = write_set(tmp_path / "set", corpus={})
    (directory / "corpus").rmdir()

    with pytest.raises(KarazhanError, match="has no corpus folder"):
        evaluate_set(directory)


def test_a_file_the_sync_skips_stops_the_evaluation(tmp_path: Path) -> None:
    corpus: dict[str, str | bytes] = {"a.md": "a\n", "b.md": b"\x00", "c.md": b"\x00"}
    directory = write_set(tmp_path / "set", corpus=corpus)

    with pytest.raises(KarazhanError, match=r"corpus/b\.md \(and 1 more\) could not be indexed"):
        evaluate_set(directory)


@pytest.mark.parametrize(
    ("where", "message"),
    [
        ("nothing", "no evaluation set 'nothing': give a folder"),
        ("./nothing", "is not an evaluation set"),
        ("scifact", 'run "karazhan eval pull scifact"'),
    ],
)
def test_what_names_no_set_says_what_to_give(
    where: str, message: str, cache: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    with pytest.raises(KarazhanError, match=message):
        evaluate_set(where)


def test_a_pull_makes_a_set_once_and_the_name_scores_it(
    cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = beir_zip()
    with serving({"scifact.zip": content}, monkeypatch) as url:
        fake_benchmark(monkeypatch, url, content)
        directory = pull_benchmark("scifact")

    # The server is gone: a second pull downloads nothing.
    assert pull_benchmark("scifact") == directory == cache.resolve() / "benchmarks" / "scifact-1"
    assert pulled_names(cache) == ["scifact-1"]
    assert (directory / "corpus" / "d1.md").read_bytes() == (
        b"# Otters\n\nThe otter swims in the river.\n"
    )
    wrapped = (directory / "corpus" / "MED-2.md").read_text(encoding="utf-8")
    assert wrapped.startswith("The oak")  # no title: no heading
    assert max(map(len, wrapped.splitlines())) <= 100
    assert len(wrapped.splitlines()) > 1
    rows = [
        json.loads(line)
        for line in (directory / "questions.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert rows == [
        {
            "id": "q1",
            "question": "otter river",
            "stratum": "all",
            "answers": [{"path": "d1.md", "grade": 2}],
        },
        {
            "id": "q2",
            "question": "oak acorns",
            "stratum": "all",
            "answers": [{"path": "MED-2.md", "grade": 1}],
        },
    ]

    report = evaluate_set("scifact")

    assert (report.set_name, report.set_version) == ("scifact", "1")
    assert report.overall.recall_at_5 == 1.0


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"not a zip", "not the BEIR dataset expected"),
        (beir_zip(name="other"), "not the BEIR dataset expected"),
        (beir_zip(documents=[{"_id": "../out", "text": "x"}], qrels=[]), "cannot be a file name"),
        (beir_zip(documents=[{"_id": "a"}]), "no '_id' or 'text'"),
        (beir_zip(documents=[BEIR_DOCUMENTS[0]] * 2), "'d1' is used twice"),
        (beir_zip(qrels=[("q1", "absent", 1)]), "which the corpus does not hold"),
        (beir_zip(qrels=[*BEIR_QRELS, ("q9", "d1", 1)]), "do not match"),
        (beir_zip(qrels=[]), "do not match"),
        (beir_zip(queries=BEIR_QUERIES[1:]), "do not match"),
    ],
)
def test_an_archive_that_cannot_be_converted_leaves_nothing(
    content: bytes, message: str, cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with serving({"scifact.zip": content}, monkeypatch) as url:
        fake_benchmark(monkeypatch, url, content)
        with pytest.raises(KarazhanError, match=message):
            pull_benchmark("scifact")

    assert pulled_names(cache) == []


def test_a_download_with_another_checksum_leaves_nothing(
    cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = beir_zip()
    with serving({"scifact.zip": content[:-1] + b"?"}, monkeypatch) as url:
        fake_benchmark(monkeypatch, url, content)
        with pytest.raises(KarazhanError, match="checksum"):
            pull_benchmark("scifact")

    assert pulled_names(cache) == []


def test_an_interrupted_pull_leaves_nothing_that_looks_whole(
    cache: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = beir_zip()

    def interrupted(archive: Path, benchmark: object, destination: Path) -> None:
        destination.mkdir()
        write_files(destination, {"set.json": "{}"})
        raise KeyboardInterrupt

    with serving({"scifact.zip": content}, monkeypatch) as url:
        fake = fake_benchmark(monkeypatch, url, content)
        monkeypatch.setitem(BENCHMARKS, "scifact", replace(fake, convert=interrupted))
        with pytest.raises(KeyboardInterrupt):
            pull_benchmark("scifact")

    assert pulled_names(cache) == []


def test_a_half_made_folder_in_the_way_is_named_not_overwritten(cache: Path) -> None:
    target = benchmark_directory(BENCHMARKS["scifact"])
    write_files(target, {"set.json": "{}"})

    with pytest.raises(KarazhanError, match="remove it and pull again"):
        pull_benchmark("scifact")

    assert (target / "set.json").exists()


def test_a_cache_that_cannot_be_written_is_a_karazhan_error(cache: Path) -> None:
    cache.write_text("a file, not a folder", encoding="utf-8")

    with pytest.raises(KarazhanError, match="cannot write"):
        pull_benchmark("scifact")


@pytest.mark.parametrize("name", list(BENCHMARKS))
def test_every_benchmark_is_pinned_and_fetched_over_https(name: str) -> None:
    benchmark = BENCHMARKS[name]

    assert re.fullmatch(r"[0-9a-f]{64}", benchmark.sha256)
    assert benchmark.size > 0
    assert benchmark.url.startswith("https://")
    assert benchmark.homepage.startswith("https://")


def test_an_unknown_benchmark_lists_the_known_ones() -> None:
    with pytest.raises(KarazhanError, match="the benchmarks are scifact, nfcorpus"):
        pull_benchmark("msmarco")
