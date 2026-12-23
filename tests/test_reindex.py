"""``doctor``'s check of the search index, and ``reindex``, which builds the index again."""

import json
import re
import sqlite3  # noqa: TID251 - damages the index, which the API cannot do
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from karazhan import (
    DoctorCheck,
    KarazhanError,
    ReindexResult,
    Tower,
    TowerBusyError,
    _moroes,
)
from karazhan._cli import main
from tests._git import write_files
from tests._towers import writing

FILES = {
    "guide.md": "# Guide\n\n## Alpha\n\nalpha text\n\n# Beta\n\nbeta text\n",
    "notes.txt": "gamma notes\n",
}
REMEDY = '; run "karazhan reindex"'
DAMAGED = "the search index is damaged" + REMEDY
SOUND = "every passage is in the search index"
MISSING = "1 passage is missing from the search index or differs from it" + REMEDY
# Everything but the segments' own records, which SQLite numbers from 1 to 10.
DESTROY_SEGMENTS = "DELETE FROM passages_fts_data WHERE id > 10"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A synced tower, the current directory, with the source ``docs``."""
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    root = tmp_path / "tower"
    root.mkdir()
    write_files(tmp_path / "docs", FILES)
    with Tower.create(root) as tower:
        tower.add_source(tmp_path / "docs")
        tower.sync()
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def tower(home: Path) -> Iterator[Tower]:
    with Tower.open(home) as opened:
        yield opened


def run(*args: str) -> Result:
    return CliRunner().invoke(main, list(args))


def damage(tower: Tower, statement: str, *values: object) -> None:
    with closing(sqlite3.connect(tower.path)) as raw:
        raw.execute(statement, values)
        raw.commit()


def rows(tower: Tower, sql: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(tower.path)) as raw:
        return raw.execute(sql).fetchall()


def index_rows(tower: Tower) -> list[tuple[object, ...]]:
    return rows(
        tower, "SELECT rowid, text, heading_path, title, path FROM passages_fts ORDER BY rowid"
    )


def check(tower: Tower, name: str = "index") -> DoctorCheck:
    return next(found for found in tower.doctor().checks if found.name == name)


def first_passage(tower: Tower) -> int:
    [(passage,)] = rows(tower, "SELECT min(id) FROM passages")
    assert isinstance(passage, int)
    return passage


def assert_repaired(tower: Tower, expected: list[tuple[object, ...]]) -> None:
    assert tower.reindex().passages == len(expected)
    assert (check(tower).status, check(tower).detail) == ("ok", SOUND)
    assert tower.doctor().ok
    assert index_rows(tower) == expected
    assert [hit.path for hit in tower.search("gamma")] == ["notes.txt"]


def test_a_sound_index_is_ok(tower: Tower) -> None:
    assert (check(tower).status, check(tower).detail) == ("ok", SOUND)


def test_an_empty_tower_has_a_sound_index(tmp_path: Path) -> None:
    with Tower.create(tmp_path) as tower:
        assert check(tower).status == "ok"
        assert tower.reindex().passages == 0


def test_a_passage_missing_from_the_index_is_reported_and_repaired(tower: Tower) -> None:
    expected = index_rows(tower)
    damage(tower, "DELETE FROM passages_fts WHERE rowid = ?", first_passage(tower))

    assert (check(tower).status, check(tower).detail) == ("fail", MISSING)
    result = run("doctor")
    assert result.exit_code == 1
    assert f"fail  index         {MISSING}" in result.stdout
    assert_repaired(tower, expected)


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE passages_fts SET text = 'x' WHERE rowid = ?",
        "UPDATE passages_fts SET heading_path = 'x' WHERE rowid = ?",
        "UPDATE passages_fts SET title = 'x' WHERE rowid = ?",
        "UPDATE passages_fts SET path = 'x' WHERE rowid = ?",
    ],
    ids=["text", "heading_path", "title", "path"],
)
def test_a_row_of_the_index_that_differs_from_its_passage_is_reported_and_repaired(
    tower: Tower, change: str
) -> None:
    expected = index_rows(tower)
    damage(tower, change, first_passage(tower))

    assert (check(tower).status, check(tower).detail) == ("fail", MISSING)
    assert_repaired(tower, expected)


def test_two_passages_missing_are_counted_in_the_plural(tower: Tower) -> None:
    damage(tower, "DELETE FROM passages_fts")
    count = len(rows(tower, "SELECT id FROM passages"))
    assert count > 1

    assert check(tower).detail == (
        f"{count} passages are missing from the search index or differ from it" + REMEDY
    )


@pytest.mark.parametrize(
    ("extra", "detail"),
    [
        ((9001,), "1 row of the search index has no passage"),
        ((9001, 9002), "2 rows of the search index have no passage"),
    ],
)
def test_a_row_of_the_index_with_no_passage_is_reported_and_repaired(
    tower: Tower, extra: tuple[int, ...], detail: str
) -> None:
    expected = index_rows(tower)
    for rowid in extra:
        damage(tower, "INSERT INTO passages_fts (rowid, text) VALUES (?, 'x')", rowid)

    assert (check(tower).status, check(tower).detail) == ("fail", detail + REMEDY)
    assert_repaired(tower, expected)


def test_destroyed_segments_are_reported_and_repaired(tower: Tower) -> None:
    expected = index_rows(tower)
    damage(tower, DESTROY_SEGMENTS)
    with pytest.raises(KarazhanError):
        tower.search("gamma")

    # Twice on one connection: the temporary table of the first check is gone after its failure.
    for _ in range(2):
        assert (check(tower).status, check(tower).detail) == ("fail", DAMAGED)
    assert run("doctor").exit_code == 1
    assert_repaired(tower, expected)


def test_the_doctor_writes_nothing_and_takes_no_lock(tower: Tower, home: Path) -> None:
    damage(tower, DESTROY_SEGMENTS)
    before = tower.path.read_bytes()
    layout = tower._layout

    with writing(layout):
        held = tower.path.read_bytes()  # the writer's session stamps nothing until it ends
        tower.doctor()
        assert tower.path.read_bytes() == held == before


@pytest.mark.parametrize(
    ("problems", "status"),
    [
        (["malformed inverted index for FTS5 table main.passages_fts"], "ok"),
        (["malformed inverted index for FTS5 table main.passages_fts", "row 1 missing"], "skip"),
    ],
)
def test_the_index_is_checked_when_every_integrity_problem_is_the_index(
    tower: Tower, monkeypatch: pytest.MonkeyPatch, problems: list[str], status: str
) -> None:
    # A newer SQLite has integrity_check look into the index itself; an older one does not.
    monkeypatch.setattr(_moroes, "integrity_problems", lambda _connection: problems)

    report = tower.doctor()

    statuses = {found.name: found.status for found in report.checks}
    assert (statuses["integrity"], statuses["orphans"], statuses["index"]) == (
        "fail",
        "skip",
        status,
    )
    assert statuses["meta"] == "skip"


def test_reindex_keeps_the_triggers_and_they_still_work(tower: Tower, home: Path) -> None:
    triggers = "SELECT name, sql FROM sqlite_schema WHERE type = 'trigger' ORDER BY name"
    before = rows(tower, triggers)
    damage(tower, DESTROY_SEGMENTS)

    tower.reindex()

    assert rows(tower, triggers) == before
    write_files(home.parent / "docs", {"new.md": "# Zeppelin\n\nmoored\n"})
    (home.parent / "docs" / "notes.txt").unlink()
    tower.sync()
    assert [hit.path for hit in tower.search("moored")] == ["new.md"]
    assert tower.search("gamma") == []
    assert check(tower).status == "ok"


def test_a_reindex_that_fails_leaves_the_index_as_it_was(
    tower: Tower, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = index_rows(tower)
    monkeypatch.setattr(_moroes, "INDEX_FILL", "INSERT INTO no_such_table VALUES (1)")

    with pytest.raises(KarazhanError, match="cannot reindex the tower"):
        tower.reindex()

    assert index_rows(tower) == before
    assert [hit.path for hit in tower.search("gamma")] == ["notes.txt"]


def test_reindex_fills_the_index_as_the_migration_that_made_it_does() -> None:
    [migration] = [step for step in _moroes.migrations() if step.name == "0004_search_index"]

    assert _moroes.INDEX_FILL in re.sub(r"\s+", " ", migration.sql).replace(";", "")


def test_the_command_says_how_many_passages_it_indexed(tower: Tower) -> None:
    count = len(rows(tower, "SELECT id FROM passages"))

    result = run("reindex")

    assert (result.exit_code, result.stderr) == (0, "")
    assert result.stdout == f"rebuilt the search index of {count} passages\n"
    assert json.loads(run("reindex", "--json").stdout) == {
        "schema_version": 1,
        "tower": str(tower.path),
        "passages": count,
    }
    assert tower.reindex() == ReindexResult(tower.path, count)


def test_one_passage_is_singular(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_files(tmp_path / "docs", {"a.txt": "one\n"})
    with Tower.create(tmp_path) as tower:
        tower.add_source(tmp_path / "docs")
        tower.sync()
    monkeypatch.chdir(tmp_path)

    assert run("reindex").stdout == "rebuilt the search index of 1 passage\n"


def test_reindex_waits_for_the_write_lock_like_other_writers(
    tower: Tower, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)

    with writing(tower._layout), Tower.open() as other, pytest.raises(TowerBusyError):
        other.reindex()
