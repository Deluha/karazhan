"""``doctor``'s check of the search index, and ``reindex``, which builds the index again."""

import json
import re
import sqlite3  # noqa: TID251 - damages the index, which the API cannot do
import tempfile
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result
from hypothesis import example, given, settings
from hypothesis import strategies as st

from karazhan import (
    DoctorCheck,
    KarazhanError,
    ReindexResult,
    Tower,
    TowerBusyError,
    _moroes,
)
from karazhan._cli import main
from tests._documents import TREES, write_tree
from tests._git import write_files
from tests._towers import damaged_tower, fresh_tower, writing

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


IN_THE_INDEX = "malformed inverted index for FTS5 table main.passages_fts"


@pytest.mark.parametrize(
    ("found", "integrity", "orphans", "index", "meta"),
    [
        ([[IN_THE_INDEX], [IN_THE_INDEX]], "fail", "skip", "fail", "skip"),
        # What a connection with old pages of the index says, once.
        ([[IN_THE_INDEX], []], "ok", "ok", "ok", "ok"),
        ([[IN_THE_INDEX, "row 1 missing"]], "fail", "skip", "skip", "skip"),
    ],
    ids=["the index alone", "the index, once", "more than the index"],
)
def test_a_complaint_about_the_index_alone_is_asked_about_twice(
    tower: Tower,
    monkeypatch: pytest.MonkeyPatch,
    found: list[list[str]],
    integrity: str,
    orphans: str,
    index: str,
    meta: str,
) -> None:
    # A newer SQLite has integrity_check look into the index itself; an older one does not.
    answers = iter(found)
    monkeypatch.setattr(_moroes, "integrity_problems", lambda _connection: next(answers))

    report = tower.doctor()

    statuses = {found.name: found.status for found in report.checks}
    assert [statuses[name] for name in ("integrity", "orphans", "index", "meta")] == [
        integrity,
        orphans,
        index,
        meta,
    ]
    assert next(answers, None) is None
    if index == "fail":
        assert next(c.detail for c in report.checks if c.name == "index") == DAMAGED


def test_damage_that_is_gone_at_a_second_look_is_not_reported(
    tower: Tower, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = iter([[_moroes.INDEX_DAMAGED], []])
    monkeypatch.setattr(_moroes, "_look_for_index_problems", lambda _connection: next(answers))

    assert check(tower).status == "ok"
    assert next(answers, None) is None


@pytest.mark.parametrize("journal_mode", ["delete", "wal"])
def test_the_doctor_of_a_tower_left_open_is_ok_after_another_one_synced(
    home: Path, monkeypatch: pytest.MonkeyPatch, journal_mode: str
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", journal_mode)
    write_files(home.parent / "more", {f"n{number}.txt": "delta words\n" for number in range(30)})
    with Tower.open(home) as first, Tower.open(home) as second:
        assert first.doctor().ok
        second.add_source(home.parent / "more")
        second.sync()

        report = first.doctor()

    # A platform may skip a check; the index's is skipped only when the integrity check failed.
    unsound = {c.name: c.status for c in report.checks if c.status not in ("ok", "skip")}
    assert unsound == {}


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
    assert list(tower.search("gamma")) == []
    assert check(tower).status == "ok"


def everything(tower: Tower) -> list[list[tuple[object, ...]]]:
    """The schema, the passages and the rows of the index."""
    return [
        rows(tower, "SELECT type, name, sql FROM sqlite_schema ORDER BY name"),
        rows(tower, "SELECT * FROM passages ORDER BY id"),
        index_rows(tower),
    ]


def writable_schema(tower: Tower) -> object:
    assert tower._connection is not None
    return tower._connection.execute("PRAGMA writable_schema").fetchone()[0]


@pytest.mark.parametrize("journal_mode", ["delete", "wal"])
def test_a_reindex_that_fails_halfway_leaves_the_tower_as_it_was(
    home: Path, monkeypatch: pytest.MonkeyPatch, journal_mode: str
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", journal_mode)
    # Both ways in: the index is dropped, or its row is deleted, and then the filling fails.
    monkeypatch.setattr(_moroes, "INDEX_FILL", "INSERT INTO no_such_table VALUES (1)")
    with Tower.open(home) as tower:
        before = everything(tower)

        with pytest.raises(KarazhanError) as raised:
            tower.reindex()

        assert str(raised.value) == (
            f"cannot reindex the tower {tower.path}: no such table: no_such_table; the index"
            " cannot be rebuilt in this file: create a new tower, add the sources and sync"
        )
        assert writable_schema(tower) == 0
        assert everything(tower) == before
        assert [hit.path for hit in tower.search("gamma")] == ["notes.txt"]


def refuse_the_drop(monkeypatch: pytest.MonkeyPatch) -> list[None]:
    """Fail the first way to make the index, as damage does, so the way by the schema is taken.

    Which real damage stops a drop depends on the SQLite version. The list grows with each try.
    """
    make_index = _moroes._make_index
    tries: list[None] = []

    def fail_once(connection: sqlite3.Connection) -> int:
        tries.append(None)
        if len(tries) == 1:
            raise sqlite3.DatabaseError("vtable constructor failed: passages_fts")
        return make_index(connection)

    monkeypatch.setattr(_moroes, "_make_index", fail_once)
    return tries


@pytest.mark.parametrize("journal_mode", ["delete", "wal"])
def test_a_reindex_through_the_schema_builds_the_index(
    home: Path, monkeypatch: pytest.MonkeyPatch, journal_mode: str
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", journal_mode)
    tries = refuse_the_drop(monkeypatch)
    with Tower.open(home) as tower:
        schema = rows(tower, "SELECT type, name, sql FROM sqlite_schema ORDER BY name")
        expected = index_rows(tower)
        damage(tower, DESTROY_SEGMENTS)

        assert_repaired(tower, expected)

        assert len(tries) == 2
        assert writable_schema(tower) == 0
        assert rows(tower, "SELECT type, name, sql FROM sqlite_schema ORDER BY name") == schema


def test_a_reindex_through_the_schema_is_not_committed_over_a_problem_quick_check_finds(
    tower: Tower, monkeypatch: pytest.MonkeyPatch
) -> None:
    with closing(sqlite3.connect(tower.path)) as raw:
        raw.execute("PRAGMA ignore_check_constraints = ON")
        raw.execute("UPDATE passages SET start_line = 0 WHERE id = ?", (first_passage(tower),))
        raw.commit()
    before = everything(tower)
    tries = refuse_the_drop(monkeypatch)

    with pytest.raises(KarazhanError, match=r"CHECK constraint failed.*create a new tower"):
        tower.reindex()

    assert len(tries) == 2
    assert everything(tower) == before
    assert writable_schema(tower) == 0


def test_a_tower_with_damaged_passages_is_told_to_make_a_new_one(tmp_path: Path) -> None:
    layout = damaged_tower(tmp_path)

    with Tower.open(layout.root) as tower, pytest.raises(KarazhanError) as raised:
        tower.reindex()

    assert str(raised.value).endswith(
        "the index cannot be rebuilt in this file: create a new tower, add the sources and sync"
    )
    assert "\n" not in str(raised.value)


def test_a_damaged_index_and_damaged_passages_are_not_put_down_to_the_index(
    tmp_path: Path,
) -> None:
    layout = damaged_tower(tmp_path)
    with closing(sqlite3.connect(layout.database)) as raw:
        raw.execute("DELETE FROM passages_fts_config")
        raw.commit()

    with Tower.open(layout.root) as tower:
        statuses = {found.name: found.status for found in tower.doctor().checks}

    assert (statuses["integrity"], statuses["index"]) == ("fail", "skip")


def overwrite_page(database: Path, table: str) -> None:
    """Zero the first page of ``table``, so that SQLite cannot read it, nor drop it."""
    with closing(sqlite3.connect(database)) as raw:
        [(root, size)] = raw.execute(
            "SELECT rootpage, (SELECT * FROM pragma_page_size) FROM sqlite_schema WHERE name = ?",
            (table,),
        )
    data = bytearray(database.read_bytes())
    data[(root - 1) * size : root * size] = bytes(size)
    database.write_bytes(bytes(data))


def test_doctor_does_not_name_reindex_for_a_page_reindex_cannot_drop(tower: Tower) -> None:
    overwrite_page(tower.path, "passages_fts_config")

    with Tower.open(tower.path.parent.parent) as reopened:
        remedies = [found for found in reopened.doctor().checks if "reindex" in found.detail]
        with pytest.raises(KarazhanError, match="create a new tower"):
            reopened.reindex()

    assert remedies == []


@pytest.mark.skipif(
    not hasattr(sqlite3.Connection, "setconfig"), reason="Python 3.12 can set defensive mode"
)
def test_a_sqlite_in_defensive_mode_leaves_the_tower_as_it_was(
    tower: Tower, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = everything(tower)
    refuse_the_drop(monkeypatch)
    connection: Any = tower._connection
    connection.setconfig(vars(sqlite3)["SQLITE_DBCONFIG_DEFENSIVE"], True)

    with pytest.raises(KarazhanError, match=r"may not be modified.*create a new tower"):
        tower.reindex()

    assert everything(tower) == before
    assert writable_schema(tower) == 0


def failing(code: int) -> Callable[..., Any]:
    def raise_it(*_arguments: object) -> None:
        error = sqlite3.OperationalError("it is not damage")
        error.sqlite_errorcode = code
        raise error

    return raise_it


@pytest.mark.parametrize(
    "code",
    [
        sqlite3.SQLITE_IOERR_READ,
        sqlite3.SQLITE_FULL,
        sqlite3.SQLITE_CANTOPEN,
        sqlite3.SQLITE_INTERRUPT,
        sqlite3.SQLITE_READONLY,
    ],
)
def test_a_tower_that_cannot_be_read_or_written_now_is_not_called_damaged(
    tower: Tower, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    monkeypatch.setattr(_moroes, "_count_terms", failing(code))
    monkeypatch.setattr(_moroes, "_make_index", failing(code))
    monkeypatch.setattr(_moroes, "_make_index_through_schema", pytest.fail)

    with pytest.raises(KarazhanError, match=r"cannot check the tower .*: it is not damage"):
        tower.doctor()
    with pytest.raises(KarazhanError, match=r"cannot reindex the tower .*: it is not damage$"):
        tower.reindex()


def test_a_busy_tower_is_not_reindexed_through_the_schema(
    tower: Tower, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_moroes, "_make_index", failing(sqlite3.SQLITE_BUSY))
    monkeypatch.setattr(_moroes, "_make_index_through_schema", pytest.fail)

    with pytest.raises(TowerBusyError):
        tower.reindex()


def test_a_closed_connection_is_not_taken_for_damage(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)
    connection = _moroes.open_tower(layout)
    connection.close()

    with pytest.raises(sqlite3.ProgrammingError):
        _moroes.index_problems(connection)


def test_reindex_creates_the_index_as_a_new_tower_has_it(tower: Tower) -> None:
    created = "SELECT sql FROM sqlite_schema WHERE name = 'passages_fts'"

    assert rows(tower, created) == [(_moroes.INDEX_CREATE,)]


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


def empty_inverted_index() -> bytes:
    """The structure record of an index with no rows."""
    with closing(sqlite3.connect(":memory:")) as raw:
        raw.execute(_moroes.INDEX_CREATE)
        [(block,)] = raw.execute("SELECT block FROM passages_fts_data WHERE id = 10").fetchall()
    assert isinstance(block, bytes)
    return block


DAMAGES: dict[str, list[str]] = {
    "the averages record gone": ["DELETE FROM passages_fts_data WHERE id = 1"],
    "the structure record gone": ["DELETE FROM passages_fts_data WHERE id = 10"],
    "the segments gone": [DESTROY_SEGMENTS],
    "all data gone": ["DELETE FROM passages_fts_data"],
    "an empty inverted index": [
        DESTROY_SEGMENTS,
        "DELETE FROM passages_fts_idx",
        "UPDATE passages_fts_data SET block = ? WHERE id = 10",
    ],
    "config emptied": ["DELETE FROM passages_fts_config"],
    "config of another version": ["UPDATE passages_fts_config SET v = 99 WHERE k = 'version'"],
    "docsize emptied": ["DELETE FROM passages_fts_docsize"],
    "idx emptied": ["DELETE FROM passages_fts_idx"],
    "content emptied": ["DELETE FROM passages_fts_content"],
    "data dropped": ["DROP TABLE passages_fts_data"],
    "idx dropped": ["DROP TABLE passages_fts_idx"],
    "content dropped": ["DROP TABLE passages_fts_content"],
    "docsize dropped": ["DROP TABLE passages_fts_docsize"],
    "config dropped": ["DROP TABLE passages_fts_config"],
    "the table and its shadows gone": ["DROP TABLE passages_fts"],
    "the table's row gone, its shadows left": [
        "PRAGMA writable_schema = ON",
        "DELETE FROM sqlite_schema WHERE name = 'passages_fts'",
    ],
    "a row missing": ["DELETE FROM passages_fts WHERE rowid = 1"],
    "a row changed": ["UPDATE passages_fts SET text = 'x' WHERE rowid = 1"],
    "an extra row": ["INSERT INTO passages_fts (rowid, text) VALUES (9001, 'x')"],
}


@pytest.mark.parametrize("statements", DAMAGES.values(), ids=DAMAGES)
def test_doctor_reports_the_damage_and_reindex_repairs_it(
    home: Path, statements: list[str]
) -> None:
    # Enough different words that the index has more than one page of them.
    words = [f"w{number:05d}" for number in range(3000)]
    many = "\n\n".join(" ".join(words[start : start + 100]) for start in range(0, len(words), 100))
    write_files(home.parent / "docs", {"words.txt": many + "\n"})
    with Tower.open(home) as tower:
        tower.sync()
        expected = index_rows(tower)
    with closing(sqlite3.connect(home / ".karazhan" / "tower.db")) as raw:
        for statement in statements:
            raw.execute(statement, (empty_inverted_index(),) if "?" in statement else ())
        raw.commit()

    with Tower.open(home) as tower:
        found = check(tower)
        assert found.status == "fail"
        assert found.detail.endswith(REMEDY)

        assert tower.reindex().passages == len(expected)

        assert tower.doctor().ok
        assert index_rows(tower) == expected
        assert [hit.path for hit in tower.search("w02999")] == ["words.txt"]
        write_files(home.parent / "docs", {"new.md": "# Zeppelin\n\nmoored\n"})
        (home.parent / "docs" / "notes.txt").unlink()
        tower.sync()
        assert [hit.path for hit in tower.search("moored")] == ["new.md"]
        assert list(tower.search("gamma")) == []
        assert tower.doctor().ok


FILLER = "a " * 5000  # past the bytes that are looked at for a NUL
AWKWARD = {
    "no passages": {"empty.md": ""},
    "punctuation only": {"a.txt": '!!! ??? -- ... "" ()\n'},
    "Chinese with no spaces": {"a.txt": "\u5854\u697c\u7684\u4e66\u9986" * 900 + "\n"},
    "Japanese with a path of its own": {"\u5854/\u66f8.txt": "\u3053\u3093\u306b\u3061\u306f\n"},
    "quotes": {"a.txt": "say \"hello\" and 'bye' AND OR NOT NEAR( * : ^\n"},
    "a NUL": {"a.txt": FILLER + "\n\nbefore\x00after and more\n"},
    "a word over the cut": {"a.txt": "x" * 295 + " abcdefghijklmnop qrs\n"},
    "one long line with no space": {"a.txt": "0," * 50_000 + "\n"},
    "one long run with no separator": {"a.txt": "x" * 100_000 + "\n"},
    "accents and combining marks": {"a.txt": "e\u0301le\u0300ve na\u00efve \u00c5ngstro\u0308m\n"},
    "stemmed words": {"a.txt": "agreed generalizations of relational authorities\n"},
}


@settings(max_examples=200)
@given(text=st.text(max_size=1000))
@example(text="0," * 50_000)
@example(text="x" * 100_000)
@example(text='" ' * 50_000)
def test_the_query_made_from_a_passage_has_a_bounded_length(text: str) -> None:
    # 300 characters of the text, each quote doubled, and the column around them.
    assert len(_moroes._phrase_of(text, "docs/a.md")) <= 2 * 300 + len('text : ""')


def assert_index_ok_after_a_sync(files: dict[str, str]) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        write_files(Path(scratch) / "docs", files)
        with Tower.create(Path(scratch) / "tower") as tower:
            tower.add_source(Path(scratch) / "docs", name="docs")
            tower.sync()
            found = check(tower)
    assert (found.status, found.detail) == ("ok", SOUND)


@pytest.mark.parametrize("files", AWKWARD.values(), ids=AWKWARD)
def test_no_false_alarm_for_awkward_text(files: dict[str, str]) -> None:
    assert_index_ok_after_a_sync(files)


@settings(max_examples=40)
@given(tree=TREES)
def test_no_false_alarm_for_any_tree_of_documents(tree: dict[str, tuple[str, str]]) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        write_tree(Path(scratch) / "docs", tree)
        with Tower.create(Path(scratch) / "tower") as tower:
            tower.add_source(Path(scratch) / "docs", name="docs")
            tower.sync()
            found = check(tower)
    assert (found.status, found.detail) == ("ok", SOUND)


@settings(max_examples=60)
@given(text=st.text(max_size=3000))
def test_no_false_alarm_for_any_text(text: str) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        (Path(scratch) / "docs").mkdir()
        (Path(scratch) / "docs" / "a.txt").write_bytes(text.encode("utf-8"))
        with Tower.create(Path(scratch) / "tower") as tower:
            tower.add_source(Path(scratch) / "docs", name="docs")
            tower.sync()
            found = check(tower)
    assert (found.status, found.detail) == ("ok", SOUND)
