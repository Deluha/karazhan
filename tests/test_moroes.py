"""Moroes: the schema, the migration runner and the checks that refuse a file that is not ours."""

import hashlib
import json
import re
import shutil
import sqlite3  # noqa: TID251 - plants a foreign file and locks or corrupts a tower on purpose
import stat
import subprocess
import sys
import threading
import types
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from importlib import resources
from pathlib import Path
from typing import cast

import pytest

from karazhan import __version__, _moroes
from karazhan._embedders import HashingEmbedder
from karazhan._errors import (
    ForeignFileError,
    KarazhanError,
    SourceNotFoundError,
    TowerBusyError,
    TowerExistsError,
    TowerNeedsMigrationError,
    TowerTooNewError,
    UnsupportedSQLiteError,
    reason,
)
from karazhan._moroes import (
    migrate_tower,
    open_tower,
    require_current,
)
from karazhan._tower import Layout, create_layout
from tests._towers import (
    FIXTURES,
    INSERT_DOCUMENT,
    LATEST_FIXTURE,
    NEXT_SCHEMA,
    SCHEMA,
    add_next_migration,
    damaged_tower,
    fresh_tower,
    next_migration,
    writing,
)


@pytest.fixture(autouse=True)
def _check_sqlite_afresh() -> Iterator[None]:
    """The start-up check remembers a pass; a test that patches SQLite's version needs it again."""
    _moroes.check_sqlite.cache_clear()
    yield
    _moroes.check_sqlite.cache_clear()


SEARCH_INDEX_PARTS = ("data", "idx", "content", "docsize", "config")


def tables(layout: Layout) -> set[str]:
    with closing(open_tower(layout)) as connection:
        rows = connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
        return {row[0] for row in rows}


MIGRATION_HASHES = {
    "0001_initial.sql": "c27b12861f4307d22181e9525cd6674b11eb37df971cf956fc47b18c78622b7a",
    "0002_document_title.sql": "f221fdab0e9d99d8a6583e79a7ddba52d6facb150138865d4dd63b02a4ac60bf",
    "0003_redaction_version.sql": (
        "6229ccbf92414c2a619640ffebb108c585d51883c3fd897b2c8ea1df190f4755"
    ),
    "0004_search_index.sql": "2d141658821ae3a0249b70016afc6662efac5c522fa3daf0f73a5a319324e5f9",
    "0005_vectors.sql": "24bf3c975df9052e0422c071733f00861603f48c11c921615c9e57dd15b3a693",
}


def migration_changes(actual: dict[str, str], pinned: dict[str, str]) -> str:
    """What differs between the migration files and their pinned hashes; empty when nothing does."""
    changed = sorted(name for name in actual.keys() & pinned.keys() if actual[name] != pinned[name])
    unpinned = sorted(actual.keys() - pinned.keys())
    gone = sorted(pinned.keys() - actual.keys())
    if not (changed or unpinned or gone):
        return ""
    return (
        f"edited: {changed}; not pinned: {unpinned}; pinned but gone: {gone}. A merged migration is"
        " never edited: write a new migration with a new number and add its hash to"
        " MIGRATION_HASHES (workflows/schema-changes.md)"
    )


def test_a_merged_migration_is_never_edited_and_a_new_one_is_pinned() -> None:
    files = (resources.files("karazhan") / "_migrations").iterdir()
    actual = {
        entry.name: hashlib.sha256(entry.read_bytes()).hexdigest()
        for entry in files
        if entry.name.endswith(".sql")
    }

    assert migration_changes(actual, MIGRATION_HASHES) == ""


@pytest.mark.parametrize(
    ("actual", "expected"),
    [
        ({"0001_a.sql": "x"}, ""),
        ({"0001_a.sql": "y"}, "edited: ['0001_a.sql']; not pinned: []; pinned but gone: []"),
        (
            {"0001_a.sql": "x", "0002_b.sql": "z"},
            "edited: []; not pinned: ['0002_b.sql']; pinned but gone: []",
        ),
        ({}, "edited: []; not pinned: []; pinned but gone: ['0001_a.sql']"),
    ],
)
def test_the_hash_check_names_an_edited_a_new_and_a_vanished_migration(
    actual: dict[str, str], expected: str
) -> None:
    message = migration_changes(actual, {"0001_a.sql": "x"})

    assert message.startswith(expected)
    if expected:
        assert "A merged migration is never edited" in message
        assert "new number" in message


def test_the_shipped_migrations_start_at_one_without_a_gap() -> None:
    versions = [step.version for step in _moroes.migrations()]

    assert versions == list(range(1, len(versions) + 1))
    assert _moroes.current_version() == versions[-1]
    assert "CREATE TABLE sources" in _moroes.migrations()[0].sql


def test_a_gap_in_the_numbering_is_a_bug_in_the_package(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "_migrations").mkdir()
    (tmp_path / "_migrations" / "0002_late.sql").write_text("SELECT 1;")
    (tmp_path / "_migrations" / "notes.txt").write_text("not a migration")
    monkeypatch.setattr(resources, "files", lambda _package: tmp_path)

    with pytest.raises(RuntimeError, match="without a gap"):
        _moroes.migrations()


def test_a_new_tower_has_the_current_schema_and_our_application_id(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)

    with closing(open_tower(layout)) as connection:
        assert connection.execute("PRAGMA application_id").fetchone() == (0x4B5A484E,)
        assert _moroes.schema_version(connection) == _moroes.current_version()
        assert connection.execute("PRAGMA foreign_keys").fetchone() == (1,)
        strict = connection.execute("SELECT name, strict FROM pragma_table_list").fetchall()
    ours = {"sources", "documents", "passages", "meta", "vectors"}
    # The search index is a virtual table, and FTS5 keeps its shadow tables beside it.
    index = {"passages_fts"} | {f"passages_fts_{part}" for part in SEARCH_INDEX_PARTS}
    assert tables(layout) == ours | index
    assert {name for name, flag in strict if flag} == ours


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files inherit the folder's ACLs")
def test_the_database_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)

    assert stat.S_IMODE(layout.database.stat().st_mode) == 0o600


def test_deleting_a_source_deletes_its_documents_and_passages(tmp_path: Path) -> None:
    with closing(open_tower(fresh_tower(tmp_path))) as connection:
        connection.execute(
            "INSERT INTO sources (name, kind, location, added_at) VALUES ('a', 'k', '/a', 't')"
        )
        connection.execute(INSERT_DOCUMENT, (1, 1, "x.md"))
        connection.execute("INSERT INTO passages VALUES (1, 1, 0, '[]', 1, 1, 'text', 'h')")

        connection.execute("DELETE FROM sources")

        assert connection.execute("SELECT count(*) FROM documents").fetchone() == (0,)
        assert connection.execute("SELECT count(*) FROM passages").fetchone() == (0,)


def test_a_passage_cannot_end_before_it_starts_nor_hold_the_wrong_type(tmp_path: Path) -> None:
    with closing(open_tower(fresh_tower(tmp_path))) as connection:
        connection.execute(
            "INSERT INTO sources (name, kind, location, added_at) VALUES ('a', 'k', '/a', 't')"
        )
        connection.execute(INSERT_DOCUMENT, (1, 1, "x.md"))

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO passages VALUES (1, 1, 0, '[]', 5, 4, 'text', 'h')")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO passages VALUES (1, 1, 0, '[]', 'x', 4, 'text', 'h')")


@pytest.mark.parametrize(
    "content",
    [b"", b"just some text, not a database " * 20, b"\x00" * 7],
    ids=["empty", "text", "short"],
)
def test_a_file_that_is_not_a_tower_is_refused(tmp_path: Path, content: bytes) -> None:
    layout = create_layout(tmp_path, {})
    layout.database.write_bytes(content)

    with pytest.raises(ForeignFileError, match=r"tower\.db"):
        open_tower(layout)


def test_an_sqlite_file_of_another_application_is_refused(tmp_path: Path) -> None:
    layout = create_layout(tmp_path, {})
    with closing(sqlite3.connect(layout.database)) as other:
        other.execute("CREATE TABLE notes (x)")
        other.execute("PRAGMA application_id = 1")

    with pytest.raises(ForeignFileError, match="an SQLite file, but not a Karazhan tower"):
        open_tower(layout)


def test_a_tower_that_is_locked_is_busy_not_foreign(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)
    with closing(sqlite3.connect(layout.database, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")

        with pytest.raises(TowerBusyError), _moroes.guard(layout, "open"):
            open_tower(layout)


def test_a_tower_of_a_newer_schema_is_refused(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)
    newer = _moroes.current_version() + 1
    with closing(sqlite3.connect(layout.database)) as raw:
        raw.execute(f"PRAGMA user_version = {newer}")

    with pytest.raises(TowerTooNewError, match=f"schema {newer}.*upgrade Karazhan"):
        open_tower(layout)


def test_an_older_tower_opens_but_is_not_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    add_next_migration(monkeypatch)

    with (
        closing(open_tower(layout)) as connection,
        pytest.raises(
            TowerNeedsMigrationError,
            match=rf'schema {SCHEMA}.*needs {NEXT_SCHEMA}.*"karazhan migrate"',
        ),
    ):
        require_current(connection, layout)


def test_a_current_tower_passes_the_currency_check(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)

    with closing(open_tower(layout)) as connection:
        require_current(connection, layout)


def test_a_migration_backs_the_tower_up_first_and_moves_the_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    add_next_migration(monkeypatch)

    with closing(open_tower(layout)) as connection:
        result = migrate_tower(connection, layout)
        assert _moroes.schema_version(connection) == NEXT_SCHEMA

    assert (result.from_version, result.to_version) == (SCHEMA, NEXT_SCHEMA)
    assert result.backup is not None
    assert result.backup.parent == layout.backups
    assert re.fullmatch(rf"tower-v{SCHEMA}-\d{{8}}T\d{{6}}Z\.db", result.backup.name)
    assert "extra" in tables(layout)
    with closing(sqlite3.connect(result.backup)) as backup:
        assert backup.execute("PRAGMA user_version").fetchone() == (SCHEMA,)
        assert backup.execute("PRAGMA application_id").fetchone() == (0x4B5A484E,)
        names = {row[0] for row in backup.execute("SELECT name FROM sqlite_schema")}
    assert "extra" not in names


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files inherit the folder's ACLs")
def test_the_backup_is_private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = fresh_tower(tmp_path)
    add_next_migration(monkeypatch)

    with closing(open_tower(layout)) as connection:
        backup = migrate_tower(connection, layout).backup

    assert backup is not None
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(layout.backups.stat().st_mode) == 0o700


def test_a_tower_that_is_current_is_not_migrated_or_backed_up(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)

    with closing(open_tower(layout)) as connection:
        result = migrate_tower(connection, layout)

    assert (result.from_version, result.to_version, result.backup) == (SCHEMA, SCHEMA, None)
    assert not layout.backups.exists()


def test_a_migration_that_fails_says_which_one_where_the_tower_is_and_where_the_backup_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    broken = next_migration(
        "half_done", "CREATE TABLE half (x INTEGER) STRICT;\nINSERT INTO nowhere;\n"
    )
    add_next_migration(monkeypatch, broken)

    with closing(open_tower(layout)) as connection:
        with pytest.raises(KarazhanError) as failure:
            migrate_tower(connection, layout)
        assert not connection.in_transaction
        assert _moroes.schema_version(connection) == SCHEMA
        assert connection.execute("PRAGMA foreign_keys").fetchone() == (1,)

    [backup] = layout.backups.glob(f"tower-v{SCHEMA}-*.db")
    assert re.fullmatch(
        rf"migration {broken.name} failed: .*; the tower is left at schema {SCHEMA}, as the"
        rf" transaction was rolled back; the backup is at {re.escape(str(backup))}",
        str(failure.value),
    )
    assert "half" not in tables(layout)


def test_a_migration_that_leaves_a_row_without_a_parent_is_rolled_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = create_layout(tmp_path, {})
    shutil.copyfile(LATEST_FIXTURE, layout.database)
    lose = next_migration("lose_the_sources", "DELETE FROM sources;\n")
    add_next_migration(monkeypatch, lose)

    with closing(open_tower(layout)) as connection:
        with pytest.raises(KarazhanError, match=rf"{lose.name} failed: foreign_key_check"):
            migrate_tower(connection, layout)
        assert _moroes.schema_version(connection) == SCHEMA
        assert connection.execute("SELECT count(*) FROM sources").fetchone() == (1,)
        assert connection.execute("PRAGMA foreign_keys").fetchone() == (1,)


REBUILD_DOCUMENTS = next_migration(
    "rebuild_documents",
    """
CREATE TABLE documents_new (
  id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
  path TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  size INTEGER NOT NULL,
  modified_ns INTEGER NOT NULL,
  parser TEXT NOT NULL,
  parser_version INTEGER NOT NULL,
  chunker_version INTEGER NOT NULL,
  synced_at TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  encoding TEXT NOT NULL DEFAULT 'utf-8',
  note TEXT,
  UNIQUE (source_id, path)
) STRICT;
INSERT INTO documents_new (id, source_id, path, content_hash, size, modified_ns, parser,
  parser_version, chunker_version, synced_at, title, encoding)
SELECT id, source_id, path, content_hash, size, modified_ns, parser, parser_version,
  chunker_version, synced_at, title, encoding FROM documents;
DROP TRIGGER passages_fts_insert;
DROP TABLE documents;
ALTER TABLE documents_new RENAME TO documents;
CREATE INDEX documents_content_hash ON documents(content_hash);
CREATE TRIGGER passages_fts_insert AFTER INSERT ON passages
BEGIN
  INSERT INTO passages_fts (rowid, text, heading_path, title, path)
    SELECT new.id, new.text, new.heading_path, d.title, d.path
    FROM documents d WHERE d.id = new.document_id;
END;
CREATE TRIGGER passages_fts_document AFTER UPDATE OF path, title ON documents
  WHEN old.path IS NOT new.path OR old.title IS NOT new.title
BEGIN
  UPDATE passages_fts SET title = new.title, path = new.path
    WHERE rowid IN (SELECT id FROM passages WHERE document_id = new.id);
END;
""",
)


def test_a_migration_may_rebuild_a_parent_table_without_losing_its_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = create_layout(tmp_path, {})
    shutil.copyfile(LATEST_FIXTURE, layout.database)
    add_next_migration(monkeypatch, REBUILD_DOCUMENTS)

    with closing(open_tower(layout)) as connection:
        migrate_tower(connection, layout)

        assert connection.execute("SELECT text FROM passages").fetchall() == [("hello tower",)]
        assert connection.execute("SELECT path, note FROM documents").fetchall() == [("a.md", None)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert _moroes.schema_version(connection) == NEXT_SCHEMA


def test_two_backups_in_one_second_get_different_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    monkeypatch.setattr(_moroes, "_utc_now", lambda _form: "20261216T101500Z")

    with closing(open_tower(layout)) as connection:
        first = _moroes._backup(connection, layout, 1)
        second = _moroes._backup(connection, layout, 1)
        third = _moroes._backup(connection, layout, 1)

    assert [path.name for path in (first, second, third)] == [
        "tower-v1-20261216T101500Z.db",
        "tower-v1-20261216T101500Z-2.db",
        "tower-v1-20261216T101500Z-3.db",
    ]


def test_a_failed_transaction_is_not_rolled_back_twice(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)

    with closing(open_tower(layout)) as connection:

        def block_that_fails() -> None:
            with _moroes._transaction(connection):
                connection.execute("ROLLBACK")  # as SQLite itself does after some errors
                raise RuntimeError("the block failed")

        with pytest.raises(RuntimeError, match="the block failed"):
            block_that_fails()
        assert not connection.in_transaction


def test_a_migration_may_hold_a_trigger_and_end_with_a_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    add_next_migration(
        monkeypatch,
        next_migration(
            "log",
            "CREATE TABLE log (x INTEGER) STRICT;\n"
            "CREATE TRIGGER sources_log AFTER INSERT ON sources\n"
            "BEGIN\n  INSERT INTO log VALUES (new.id);\nEND;\n"
            "-- nothing follows\n",
        ),
    )

    with closing(open_tower(layout)) as connection:
        migrate_tower(connection, layout)
        connection.execute(
            "INSERT INTO sources (name, kind, location, added_at) VALUES ('a', 'k', '/a', 't')"
        )
        assert connection.execute("SELECT x FROM log").fetchone() == (1,)


def fixture_files() -> list[Path]:
    return sorted(FIXTURES.glob("schema-*.db"))


def test_every_past_schema_version_has_a_fixture_tower() -> None:
    present = {int(fixture.stem.removeprefix("schema-")) for fixture in fixture_files()}

    missing = set(range(1, _moroes.current_version())) - present
    assert not missing, f"commit a fixture tower under tests/fixtures/towers/ for schema {missing}"


@pytest.mark.parametrize("fixture", fixture_files(), ids=lambda path: path.stem)
def test_a_fixture_tower_migrates_to_the_current_schema(tmp_path: Path, fixture: Path) -> None:
    layout = create_layout(tmp_path, {})
    shutil.copyfile(fixture, layout.database)

    with closing(open_tower(layout)) as connection:
        assert _moroes.schema_version(connection) == int(fixture.stem.removeprefix("schema-"))
        migrate_tower(connection, layout)

        require_current(connection, layout)
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("SELECT text FROM passages").fetchall() == [("hello tower",)]


def test_migrating_the_first_schema_gives_each_document_its_defaults(tmp_path: Path) -> None:
    layout = create_layout(tmp_path, {})
    shutil.copyfile(FIXTURES / "schema-0001.db", layout.database)

    with closing(open_tower(layout)) as connection:
        result = migrate_tower(connection, layout)

        assert (result.from_version, result.to_version) == (1, SCHEMA)
        rows = connection.execute("SELECT path, title, encoding FROM documents").fetchall()
        assert rows == [("a.md", "", "utf-8")]
        assert connection.execute("SELECT text FROM passages").fetchall() == [("hello tower",)]


def test_migrating_a_tower_built_before_redaction_leaves_its_documents_unredacted(
    tmp_path: Path,
) -> None:
    layout = create_layout(tmp_path, {})
    shutil.copyfile(FIXTURES / "schema-0002.db", layout.database)

    with closing(open_tower(layout)) as connection:
        result = migrate_tower(connection, layout)

        assert (result.from_version, result.to_version) == (2, SCHEMA)
        rows = connection.execute("SELECT path, title, redaction_version FROM documents")
        assert rows.fetchall() == [("a.md", "A", "")]
        assert connection.execute("SELECT text FROM passages").fetchall() == [("hello tower",)]
        # Not the current version, so the next sync re-parses it.
        assert _moroes.stale_documents(connection, {"markdown": 1}, 1, "gitleaks-8.30.1+1") == 1


def test_a_fresh_tower_has_the_redaction_version_column_with_an_empty_default(
    tmp_path: Path,
) -> None:
    layout = fresh_tower(tmp_path)
    add_rows(layout)

    with closing(open_tower(layout)) as connection:
        columns = connection.execute("PRAGMA table_info(documents)").fetchall()
        [column] = [c for c in columns if c[1] == "redaction_version"]
        assert (column[2], column[3], column[4]) == ("TEXT", 1, "''")
        assert connection.execute("SELECT redaction_version FROM documents").fetchall() == [("",)]


def test_migrating_a_tower_built_before_the_search_index_indexes_its_passages(
    tmp_path: Path,
) -> None:
    layout = create_layout(tmp_path, {})
    shutil.copyfile(FIXTURES / "schema-0003.db", layout.database)

    with closing(open_tower(layout)) as connection:
        result = migrate_tower(connection, layout)

        assert (result.from_version, result.to_version) == (3, SCHEMA)
        indexed = connection.execute(
            "SELECT rowid, text, heading_path, title, path FROM passages_fts"
        )
        assert indexed.fetchall() == [(1, "hello tower", '["A"]', "A", "a.md")]
        found = "SELECT rowid FROM passages_fts WHERE passages_fts MATCH ?"
        assert connection.execute(found, ("towers",)).fetchall() == [(1,)]
        assert connection.execute(found, ("title: a AND path: a",)).fetchall() == [(1,)]


def test_the_fixture_tower_of_the_search_index_holds_a_row_in_every_table() -> None:
    with closing(sqlite3.connect(FIXTURES / "schema-0004.db")) as raw:
        assert raw.execute("PRAGMA user_version").fetchone() == (4,)
        counts = raw.execute(
            "SELECT (SELECT count(*) FROM sources), (SELECT count(*) FROM documents),"
            " (SELECT count(*) FROM passages), (SELECT count(*) FROM meta),"
            " (SELECT count(*) FROM passages_fts)"
        ).fetchone()
        assert all(count >= 1 for count in counts), counts
        assert raw.execute("SELECT rowid, title, path FROM passages_fts").fetchall() == [
            (1, "A", "a.md")
        ]


def test_migrating_a_tower_built_before_the_vectors_gives_it_none(tmp_path: Path) -> None:
    layout = create_layout(tmp_path, {})
    shutil.copyfile(FIXTURES / "schema-0004.db", layout.database)

    with closing(open_tower(layout)) as connection:
        result = migrate_tower(connection, layout)

        assert (result.from_version, result.to_version) == (4, SCHEMA)
        assert _moroes.vector_counts(connection) == (0, 0)
        assert _moroes.unembedded_count(connection) == 1


def test_the_fixture_tower_of_the_vectors_holds_a_row_in_every_table() -> None:
    with closing(sqlite3.connect(FIXTURES / "schema-0005.db")) as raw:
        assert raw.execute("PRAGMA user_version").fetchone() == (5,)
        counts = raw.execute(
            "SELECT (SELECT count(*) FROM sources), (SELECT count(*) FROM documents),"
            " (SELECT count(*) FROM passages), (SELECT count(*) FROM meta),"
            " (SELECT count(*) FROM passages_fts), (SELECT count(*) FROM vectors)"
        ).fetchone()
        assert all(count >= 1 for count in counts), counts
        [(passage, truncated, vector)] = raw.execute("SELECT * FROM vectors").fetchall()
        assert (passage, truncated) == (1, 0)
        assert vector == HashingEmbedder().embed_documents(["A\nhello tower"]).vectors[0]


def test_a_document_is_stale_when_its_parser_chunker_or_redaction_is_not_the_current_one(
    tmp_path: Path,
) -> None:
    layout = fresh_tower(tmp_path)
    add_rows(layout)
    with closing(sqlite3.connect(layout.database)) as raw:
        raw.execute("UPDATE documents SET parser = 'markdown', parser_version = 2")
        raw.commit()

    with closing(open_tower(layout)) as connection:
        assert _moroes.stale_documents(connection, {"markdown": 2}, 1, "") == 0
        assert _moroes.stale_documents(connection, {"markdown": 3}, 1, "") == 1
        assert _moroes.stale_documents(connection, {"markdown": 2}, 2, "") == 1
        assert _moroes.stale_documents(connection, {"text": 2}, 1, "") == 1
        assert _moroes.stale_documents(connection, {"markdown": 2}, 1, "new") == 1


def meta(layout: Layout) -> dict[str, str]:
    with closing(open_tower(layout)) as connection:
        return dict(connection.execute("SELECT key, value FROM meta").fetchall())


def journal_mode(layout: Layout) -> str:
    with closing(open_tower(layout)) as connection:
        return str(connection.execute("PRAGMA journal_mode").fetchone()[0])


def test_a_new_tower_records_who_made_it_and_an_empty_fingerprint(tmp_path: Path) -> None:
    rows = meta(fresh_tower(tmp_path))

    assert rows.keys() == {"created_at", "created_by", "last_written_by", "fingerprint"}
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", rows["created_at"])
    assert rows["created_by"] == rows["last_written_by"] == f"karazhan {__version__}"
    assert json.loads(rows["fingerprint"]) == {
        "parsers": {},
        "chunker": None,
        "tokenizer": None,
        "redaction": None,
        "embedding": None,
    }


def test_a_write_session_records_who_wrote_last(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)
    with closing(open_tower(layout)) as connection:
        connection.execute("UPDATE meta SET value = 'karazhan 0.0.1' WHERE key = 'last_written_by'")

    with writing(layout, "delete"):
        pass

    assert meta(layout)["last_written_by"] == f"karazhan {__version__}"
    assert meta(layout)["created_by"] == f"karazhan {__version__}"


def test_a_write_session_that_fails_records_nothing(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)
    with closing(open_tower(layout)) as connection:
        connection.execute("UPDATE meta SET value = 'karazhan 0.0.1' WHERE key = 'last_written_by'")

    with pytest.raises(ValueError, match="stop"), writing(layout, "delete"):
        raise ValueError("stop")

    assert meta(layout)["last_written_by"] == "karazhan 0.0.1"


def test_a_write_session_can_migrate_an_older_tower(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    add_next_migration(monkeypatch)

    with writing(layout, "delete") as connection:
        migrate_tower(connection, layout)

    with closing(open_tower(layout)) as connection:
        assert _moroes.schema_version(connection) == NEXT_SCHEMA


def test_a_second_writer_gets_a_clear_message_and_the_first_is_not_disturbed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)

    with writing(layout, "delete") as connection:
        with (
            pytest.raises(TowerBusyError, match="another process is using this tower"),
            writing(layout, "delete"),
        ):
            pytest.fail("the second writer must not start")
        connection.execute("UPDATE meta SET value = 'kept' WHERE key = 'created_by'")

    with writing(layout, "delete"):
        pass
    assert meta(layout)["created_by"] == "kept"


def test_a_lock_is_free_again_when_its_process_dies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    holder = (
        "import sys\n"
        "from pathlib import Path\n"
        "from contextlib import closing\n"
        "from karazhan._moroes import open_tower, write_session\n"
        "from karazhan._tower import Layout\n"
        "layout = Layout(Path(sys.argv[1]))\n"
        "with closing(open_tower(layout)) as connection:\n"
        "    with write_session(layout, connection, 'delete'):\n"
        "        print('locked', flush=True)\n"
        "        sys.stdin.read()\n"
    )
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", holder, str(layout.root)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline() == "locked\n"
        monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)
        with pytest.raises(TowerBusyError), writing(layout, "delete"):
            pytest.fail("the other process holds the lock")
    finally:
        process.kill()
        process.wait()
        for stream in (process.stdin, process.stdout):
            if stream:
                stream.close()

    with writing(layout, "delete"):
        pass


def test_a_reader_reads_while_a_writer_holds_a_write_transaction(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path, "wal")

    with writing(layout, "wal") as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE meta SET value = 'uncommitted' WHERE key = 'created_by'")

        assert meta(layout)["created_by"] == f"karazhan {__version__}"
        writer.execute("ROLLBACK")


@pytest.mark.parametrize(("configured", "expected"), [("wal", "wal"), ("delete", "delete")])
def test_the_configured_journal_mode_is_used(
    tmp_path: Path, configured: str, expected: str
) -> None:
    assert journal_mode(fresh_tower(tmp_path, configured)) == expected


def test_auto_uses_write_ahead_logging_on_a_local_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_moroes, "network_filesystem", lambda _path: None)

    assert journal_mode(fresh_tower(tmp_path, "auto")) == "wal"


def test_auto_falls_back_to_a_rollback_journal_on_a_network_file_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path, "wal")
    monkeypatch.setattr(_moroes, "network_filesystem", lambda _path: "nfs")

    with writing(layout, "auto"):
        pass

    assert journal_mode(layout) == "delete"


def test_every_connection_overwrites_what_it_deletes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    add_rows(layout)
    real_open = _moroes._open

    def open_with_it_off(path: Path, *, read_only: bool) -> sqlite3.Connection:
        """As a SQLite built without ``SECURE_DELETE`` opens: some builds turn it on, some not."""
        connection = real_open(path, read_only=read_only)
        connection.execute("PRAGMA secure_delete = OFF")
        return connection

    monkeypatch.setattr(_moroes, "_open", open_with_it_off)

    with closing(open_tower(layout)) as connection:
        assert connection.execute("PRAGMA secure_delete").fetchone() == (1,)
        connection.execute("UPDATE passages SET text = ?", ("a unique sentence to look for",))
        connection.execute("DELETE FROM passages")

    assert b"a unique sentence to look for" not in layout.database.read_bytes()


def test_a_place_that_cannot_log_ahead_falls_back_on_auto_and_fails_on_wal(
    tmp_path: Path,
) -> None:
    layout = Layout(tmp_path)
    with closing(_moroes.connect(Path(":memory:"))) as connection:
        _moroes.apply_journal_mode(connection, layout, "auto")
        assert connection.execute("PRAGMA journal_mode").fetchone() == ("memory",)
        with pytest.raises(KarazhanError, match='journal_mode to "auto" or "delete"'):
            _moroes.apply_journal_mode(connection, layout, "wal")


def test_a_write_session_leaves_no_log_behind_while_a_reader_stays_open(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path, "wal")
    log = layout.database.with_name("tower.db-wal")

    with closing(open_tower(layout)) as reader:
        reader.execute("SELECT count(*) FROM meta").fetchall()
        with writing(layout, "wal") as connection:
            connection.execute("UPDATE meta SET value = 'x' WHERE key = 'created_by'")
            assert log.stat().st_size > 0

        assert log.stat().st_size == 0


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files inherit the folder's ACLs")
def test_the_log_files_are_private_too(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path, "wal")

    with writing(layout, "wal") as connection:
        connection.execute("UPDATE meta SET value = 'x' WHERE key = 'created_by'")
        for suffix in ("-wal", "-shm"):
            part = layout.database.with_name("tower.db" + suffix)
            assert stat.S_IMODE(part.stat().st_mode) == 0o600


def test_the_installed_sqlite_passes_the_start_up_check() -> None:
    _moroes.check_sqlite()


def test_a_sqlite_older_than_the_minimum_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sqlite3, "sqlite_version", "3.37.1")
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 37, 1))

    with pytest.raises(UnsupportedSQLiteError, match=r"SQLite 3\.37\.1 is too old.*3\.37\.2"):
        _moroes.check_sqlite()


def test_a_sqlite_without_fts5_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(_moroes, "_has_fts5", lambda: False)

    with pytest.raises(UnsupportedSQLiteError, match="built without FTS5"):
        _moroes.check_sqlite()
    with pytest.raises(UnsupportedSQLiteError, match="built without FTS5"):
        _moroes.connect(tmp_path / "x.db")


MOUNTINFO = r"""
22 28 0:21 / /proc rw,relatime - proc proc rw
28 1 254:0 / / rw,relatime - ext4 /dev/vda rw
41 28 0:40 / /mnt/share rw,relatime shared:5 - nfs4 server:/export rw,vers=4.2
42 41 0:41 / /mnt/share/local rw,relatime - ext4 /dev/vdb rw
43 28 0:42 / /mnt/with\040space rw,relatime - cifs //server/share rw
44 28 0:43 / /mnt/stacked rw,relatime - nfs server:/a rw
45 28 0:44 / /mnt/stacked rw,relatime - ext4 /dev/vdc rw
not a mount line
"""


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/home/ada/notes", "ext4"),
        ("/mnt/share/notes", "nfs4"),
        ("/mnt/share", "nfs4"),
        ("/mnt/share/local/notes", "ext4"),
        ("/mnt/with space/notes", "cifs"),
        ("/mnt/stacked/x", "ext4"),
        ("/mnt/shared", "ext4"),
    ],
)
def test_the_file_system_of_a_path_comes_from_the_deepest_latest_mount(
    path: str, expected: str
) -> None:
    assert _moroes._filesystem_of(Path(path), MOUNTINFO) == expected


def test_a_path_outside_every_mount_has_no_file_system() -> None:
    assert _moroes._filesystem_of(Path("/anywhere"), "") is None


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc/self/mountinfo")
def test_a_network_file_system_is_named_and_a_local_one_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mountinfo = f"1 0 0:1 / / rw - ext4 /dev/vda rw\n2 1 0:2 / {tmp_path.resolve()} rw - 9p x rw\n"
    monkeypatch.setattr(_moroes, "_read_mountinfo", lambda: mountinfo)
    assert _moroes.network_filesystem(tmp_path) == "9p"

    monkeypatch.setattr(_moroes, "_read_mountinfo", lambda: "1 0 0:1 / / rw - ext4 /dev/vda rw\n")
    assert _moroes.network_filesystem(tmp_path) is None


def test_the_location_of_a_tower_is_not_checked_on_macos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")

    assert _moroes.network_filesystem(tmp_path) is None


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("file:///C:/a%20b/t%3F.db", "file:///C:/a%20b/t%3F.db?mode=ro"),
        # SQLite takes no server as a URI's host.
        ("file://server/share/t.db", "file:////server/share/t.db?mode=ro"),
        ("file:////server/share/t.db", "file:////server/share/t.db?mode=ro"),
    ],
)
def test_the_uri_of_a_read_only_tower_has_no_host(uri: str, expected: str) -> None:
    path = types.SimpleNamespace(as_uri=lambda: uri)  # a Windows path, on any system

    assert _moroes._read_only_uri(cast(Path, path)) == expected


def test_a_temporary_directory_is_not_on_a_network_file_system(tmp_path: Path) -> None:
    assert _moroes.network_filesystem(tmp_path) is None


@pytest.mark.parametrize(
    ("drive", "is_share"),
    [
        ("\\\\server\\share", True),
        ("\\\\?\\UNC\\server\\share", True),
        ("\\\\?\\C:", False),
        ("C:", False),
        ("", False),
    ],
)
def test_a_windows_share_is_told_from_a_local_drive(drive: str, is_share: bool) -> None:
    assert _moroes._is_unc_drive(drive) is is_share


def add_rows(layout: Layout, *, orphan: bool = False) -> None:
    """One source, document and passage; ``orphan`` adds a document whose source is gone."""
    with closing(sqlite3.connect(layout.database, isolation_level=None)) as raw:
        raw.execute(
            "INSERT INTO sources (name, kind, location, added_at) VALUES ('a', 'k', '/a', 't')"
        )
        raw.execute(INSERT_DOCUMENT, (1, 1, "x.md"))
        raw.execute("INSERT INTO passages VALUES (1, 1, 0, '[]', 1, 1, 'text', 'h')")
        if orphan:  # foreign keys are off on a raw connection
            raw.execute(INSERT_DOCUMENT, (2, 99, "y.md"))


def test_the_counts_and_the_meta_are_read_from_the_tower(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)
    add_rows(layout)

    with closing(open_tower(layout)) as connection:
        assert _moroes.counts(connection) == (1, 1, 1)
        assert _moroes.passage_count(connection) == 1
        assert _moroes.stale_documents(connection, {"markdown": 1}, 1, "") == 0
        assert _moroes.read_meta(connection)["created_by"] == f"karazhan {__version__}"
        assert "ENABLE_FTS5" in _moroes.compile_options(connection)
        assert _moroes.current_journal_mode(connection) == "delete"


def test_a_sound_tower_has_no_integrity_problem_and_no_orphan(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)
    add_rows(layout)

    with closing(open_tower(layout)) as connection:
        assert _moroes.integrity_problems(connection) == []
        assert _moroes.orphan_rows(connection) == 0


def test_a_row_without_its_parent_is_counted(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)
    add_rows(layout, orphan=True)

    with closing(open_tower(layout)) as connection:
        assert _moroes.orphan_rows(connection) == 1


def test_a_damaged_file_is_an_integrity_problem_not_a_crash(tmp_path: Path) -> None:
    layout = damaged_tower(tmp_path)

    with closing(open_tower(layout)) as connection:
        assert _moroes.integrity_problems(connection)


def test_an_export_is_a_tower_of_its_own_and_private(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path / "source", "wal")
    add_rows(layout)
    copy = tmp_path / "copy"
    copy.mkdir()
    with closing(open_tower(layout)) as connection:
        _moroes.export_to(connection, copy / "notes.db")

    other = create_layout(tmp_path / "other", {})
    shutil.copyfile(copy / "notes.db", other.database)
    with closing(open_tower(other)) as connection:
        require_current(connection, other)
        assert _moroes.counts(connection) == (1, 1, 1)
        assert _moroes.current_journal_mode(connection) == "delete"
    assert sorted(path.name for path in copy.iterdir()) == ["notes.db"]
    if sys.platform != "win32":
        assert stat.S_IMODE((copy / "notes.db").stat().st_mode) == 0o600


def test_an_export_never_overwrites_a_file(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)
    target = tmp_path / "taken.db"
    target.write_text("precious")

    with (
        closing(open_tower(layout)) as connection,
        pytest.raises(KarazhanError, match=r"taken\.db already exists"),
    ):
        _moroes.export_to(connection, target)

    assert target.read_text() == "precious"


def test_an_export_into_a_missing_directory_is_a_clear_error(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)

    with (
        closing(open_tower(layout)) as connection,
        pytest.raises(KarazhanError, match=r"cannot write .*gone.*x\.db"),
    ):
        _moroes.export_to(connection, tmp_path / "gone" / "x.db")


def test_an_export_that_fails_leaves_no_file_behind(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)
    target = tmp_path / "x.db"

    with closing(open_tower(layout)) as connection:
        connection.execute("BEGIN")  # VACUUM cannot run inside a transaction
        with pytest.raises(sqlite3.OperationalError):
            _moroes.export_to(connection, target)

    assert not target.exists()


def test_a_failure_of_sqlite_or_the_file_system_names_the_tower_and_the_operation() -> None:
    layout = Layout(Path("/somewhere"))

    with (
        pytest.raises(KarazhanError, match=r"cannot read the tower .*tower\.db: disk I/O error"),
        _moroes.guard(layout, "read"),
    ):
        raise sqlite3.DatabaseError("disk I/O error")
    with (
        pytest.raises(KarazhanError, match=r"cannot export the tower .*tower\.db: No space"),
        _moroes.guard(layout, "export"),
    ):
        raise OSError(28, "No space left on device")
    with pytest.raises(ValueError, match="a bug"), _moroes.guard(layout, "read"):
        raise ValueError("a bug")


# init is all or nothing.


def test_a_tower_that_fails_to_build_leaves_no_tower_and_the_next_init_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = create_layout(tmp_path, {})

    def crash(_connection: object, _rows: object) -> None:
        raise RuntimeError("the machine lost power")

    with monkeypatch.context() as broken:
        broken.setattr(_moroes, "_set_meta", crash)
        with pytest.raises(RuntimeError, match="lost power"):
            _moroes.create_tower(layout, "delete")

    assert not layout.database.exists()
    assert layout.staging.exists()  # what a crash leaves behind

    _moroes.create_tower(layout, "delete")

    assert not layout.staging.exists()
    assert set(meta(layout)) == {"created_at", "created_by", "last_written_by", "fingerprint"}


def test_whatever_a_crashed_init_left_is_removed_by_the_next(tmp_path: Path) -> None:
    layout = create_layout(tmp_path, {})
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(f"{layout.staging}{suffix}").write_bytes(b"left behind by a crash " * 50)

    _moroes.create_tower(layout, "delete")

    assert sorted(path.name for path in layout.directory.iterdir() if "tower.db" in path.name) == [
        "tower.db"
    ]
    with closing(open_tower(layout)) as connection:
        require_current(connection, layout)


def test_a_tower_is_built_in_the_mode_asked_for_and_moved_in_whole(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path, "wal")

    assert journal_mode(layout) == "wal"
    assert not layout.staging.exists()
    assert set(meta(layout)) == {"created_at", "created_by", "last_written_by", "fingerprint"}


def test_a_second_init_that_waited_for_the_lock_finds_the_tower_and_changes_nothing(
    tmp_path: Path,
) -> None:
    layout = fresh_tower(tmp_path)
    before = layout.database.read_bytes()

    with pytest.raises(TowerExistsError, match=r"a tower already exists in .*\.karazhan"):
        _moroes.create_tower(layout, "delete")

    assert layout.database.read_bytes() == before
    assert not layout.staging.exists()


def test_two_inits_at_once_make_one_tower_and_the_loser_is_told(tmp_path: Path) -> None:
    layout = create_layout(tmp_path, {})
    start = threading.Barrier(2)

    def init() -> str:
        start.wait()
        try:
            with _moroes.guard(layout, "create"):
                _moroes.create_tower(layout, "delete")
        except TowerExistsError:
            return "exists"
        return "created"

    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(lambda _: init(), range(2)))

    assert outcomes == ["created", "exists"]
    with closing(open_tower(layout)) as connection:
        require_current(connection, layout)


def test_a_karazhan_file_with_no_schema_is_damaged_not_in_need_of_migration(
    tmp_path: Path,
) -> None:
    layout = create_layout(tmp_path, {})
    with closing(sqlite3.connect(layout.database)) as raw:
        raw.execute(f"PRAGMA application_id = {0x4B5A484E}")

    with pytest.raises(
        ForeignFileError, match=r'no schema.*damaged; remove it and run "karazhan init"'
    ):
        open_tower(layout)


# A COMMIT that fails.


class FailingCommit:
    """A connection whose COMMIT fails, as a full disk or an I/O error would make it."""

    def __init__(self, connection: _moroes.Connection) -> None:
        self._connection = connection

    def execute(self, sql: str, *arguments: object) -> sqlite3.Cursor:
        if sql == "COMMIT":
            raise sqlite3.OperationalError("disk I/O error")
        return self._connection.execute(sql, *arguments)  # type: ignore[arg-type]

    def __getattr__(self, name: str) -> object:
        return getattr(self._connection, name)


def test_a_commit_that_fails_is_rolled_back_and_the_failure_says_where_the_tower_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    add_next_migration(monkeypatch)

    with closing(open_tower(layout)) as real:
        connection = cast(_moroes.Connection, FailingCommit(real))
        with pytest.raises(KarazhanError) as failure:
            migrate_tower(connection, layout)

        assert not real.in_transaction
        assert real.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert _moroes.schema_version(real) == SCHEMA
    [backup] = layout.backups.glob(f"tower-v{SCHEMA}-*.db")
    assert str(failure.value).endswith(
        f"disk I/O error; the tower is left at schema {SCHEMA}, as the transaction was rolled back;"
        f" the backup is at {backup}"
    )
    assert "extra" not in tables(layout)


def test_a_commit_a_reader_blocks_leaves_a_clean_connection_and_a_retry_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    add_next_migration(monkeypatch)
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)

    with closing(open_tower(layout)) as connection:
        with closing(sqlite3.connect(layout.database, isolation_level=None)) as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT count(*) FROM meta").fetchall()  # holds a shared lock

            with pytest.raises(TowerBusyError), _moroes.guard(layout, "migrate"):
                migrate_tower(connection, layout)

            assert not connection.in_transaction
            assert connection.execute("PRAGMA foreign_keys").fetchone() == (1,)
            assert _moroes.schema_version(connection) == SCHEMA

        assert migrate_tower(connection, layout).to_version == NEXT_SCHEMA


@pytest.mark.parametrize(
    ("configured", "wanted", "actual", "settled"),
    [
        ("auto", "wal", "wal", True),
        ("auto", "wal", "delete", True),  # SQLite may have refused write-ahead logging
        ("auto", "delete", "delete", True),
        ("auto", "delete", "wal", False),  # a network drive: move out
        ("wal", "wal", "delete", False),
        ("wal", "wal", "wal", True),
        ("delete", "delete", "wal", False),
        ("delete", "delete", "delete", True),
    ],
)
def test_which_journal_modes_meet_which_configuration(
    configured: str, wanted: str, actual: str, settled: bool
) -> None:
    assert _moroes.journal_mode_ok(configured, wanted, actual) is settled


def test_a_busy_stamp_after_the_work_is_committed_warns_and_keeps_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    layout = fresh_tower(tmp_path)
    add_next_migration(monkeypatch)

    def busy(_connection: object, _rows: object) -> None:
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise error

    with closing(open_tower(layout)) as connection:
        with _moroes.write_session(layout, connection, "delete"):
            result = migrate_tower(connection, layout)
            monkeypatch.setattr(_moroes, "_set_meta", busy)

        assert (result.from_version, result.to_version) == (SCHEMA, NEXT_SCHEMA)
        assert _moroes.schema_version(connection) == NEXT_SCHEMA
    assert [record.getMessage() for record in caplog.records] == [
        "the tower was written, but who wrote it could not be recorded: busy"
    ]


def test_a_stamp_that_fails_for_another_reason_is_not_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)

    def broken(_connection: object, _rows: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    with (
        closing(open_tower(layout)) as connection,
        pytest.raises(sqlite3.OperationalError, match="disk I/O error"),
        _moroes.write_session(layout, connection, "delete"),
    ):
        monkeypatch.setattr(_moroes, "_set_meta", broken)


def test_a_reason_is_the_operating_systems_words_or_the_error_itself() -> None:
    assert reason(OSError(28, "No space left on device")) == "No space left on device"
    assert reason(OSError("something odd")) == "something odd"


def test_a_named_source_is_looked_up_without_counting_what_it_holds(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)
    add_rows(layout)
    statements: list[str] = []

    with closing(open_tower(layout)) as connection:
        connection.set_trace_callback(statements.append)
        _moroes.require_sources(connection, ["a", "a"])
        with pytest.raises(SourceNotFoundError, match="no source named 'nope'"):
            _moroes.require_sources(connection, ["a", "nope"])
        with pytest.raises(SourceNotFoundError):
            _moroes.require_sources(connection, ["\udc80"])

    assert statements
    assert not any("passages" in statement for statement in statements)
