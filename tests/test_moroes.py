"""Moroes: the schema, the migration runner and the checks that refuse a file that is not ours."""

import re
import shutil
import sqlite3
import stat
import sys
from contextlib import closing
from importlib import resources
from pathlib import Path

import pytest

from karazhan import _moroes
from karazhan._errors import ForeignFileError, TowerNeedsMigrationError, TowerTooNewError
from karazhan._moroes import Migration, create_tower, migrate_tower, open_tower, require_current
from karazhan._tower import Layout, create_layout

FIXTURES = Path(__file__).parent / "fixtures" / "towers"
EXTRA_TABLE = Migration(2, "CREATE TABLE extra (x INTEGER) STRICT;\n")


def fresh_tower(root: Path) -> Layout:
    layout = create_layout(root, {})
    create_tower(layout)
    return layout


def tables(layout: Layout) -> set[str]:
    with closing(open_tower(layout)) as connection:
        rows = connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
        return {row[0] for row in rows}


def add_next_migration(monkeypatch: pytest.MonkeyPatch, step: Migration = EXTRA_TABLE) -> None:
    """Make this Karazhan know one schema version more than the towers built so far."""
    steps = [*_moroes.migrations(), step]
    monkeypatch.setattr(_moroes, "migrations", lambda: steps)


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
    assert tables(layout) == {"sources", "documents", "passages", "meta"}
    assert {name for name, flag in strict if flag} == {"sources", "documents", "passages", "meta"}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files inherit the folder's ACLs")
def test_the_database_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)

    assert stat.S_IMODE(layout.database.stat().st_mode) == 0o600


def test_deleting_a_source_deletes_its_documents_and_passages(tmp_path: Path) -> None:
    with closing(open_tower(fresh_tower(tmp_path))) as connection:
        connection.execute(
            "INSERT INTO sources (name, kind, location, added_at) VALUES ('a', 'k', '/a', 't')"
        )
        connection.execute(
            "INSERT INTO documents VALUES (1, 1, 'x.md', 'h', 1, 1, 'markdown', 1, 1, 't')"
        )
        connection.execute("INSERT INTO passages VALUES (1, 1, 0, '[]', 1, 1, 'text', 'h')")

        connection.execute("DELETE FROM sources")

        assert connection.execute("SELECT count(*) FROM documents").fetchone() == (0,)
        assert connection.execute("SELECT count(*) FROM passages").fetchone() == (0,)


def test_a_passage_cannot_end_before_it_starts_nor_hold_the_wrong_type(tmp_path: Path) -> None:
    with closing(open_tower(fresh_tower(tmp_path))) as connection:
        connection.execute(
            "INSERT INTO sources (name, kind, location, added_at) VALUES ('a', 'k', '/a', 't')"
        )
        connection.execute(
            "INSERT INTO documents VALUES (1, 1, 'x.md', 'h', 1, 1, 'markdown', 1, 1, 't')"
        )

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


def test_a_tower_that_is_locked_is_not_called_foreign(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)
    with closing(sqlite3.connect(layout.database, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")

        with pytest.raises(sqlite3.OperationalError, match="locked"):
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
        pytest.raises(TowerNeedsMigrationError, match=r'schema 1.*needs 2.*"karazhan migrate"'),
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
        assert _moroes.schema_version(connection) == 2

    assert (result.from_version, result.to_version) == (1, 2)
    assert result.backup is not None
    assert result.backup.parent == layout.backups
    assert re.fullmatch(r"tower-v1-\d{8}T\d{6}Z\.db", result.backup.name)
    assert "extra" in tables(layout)
    with closing(sqlite3.connect(result.backup)) as backup:
        assert backup.execute("PRAGMA user_version").fetchone() == (1,)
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

    assert (result.from_version, result.to_version, result.backup) == (1, 1, None)
    assert not layout.backups.exists()


def test_a_migration_that_fails_changes_nothing_but_leaves_the_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    add_next_migration(
        monkeypatch, Migration(2, "CREATE TABLE half (x INTEGER) STRICT;\nINSERT INTO nowhere;\n")
    )

    with closing(open_tower(layout)) as connection:
        with pytest.raises(sqlite3.OperationalError, match=r"syntax error|no such table"):
            migrate_tower(connection, layout)
        assert not connection.in_transaction
        assert _moroes.schema_version(connection) == 1

    assert "half" not in tables(layout)
    assert len(list(layout.backups.glob("tower-v1-*.db"))) == 1


def test_a_migration_may_hold_a_trigger_and_end_with_a_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path)
    add_next_migration(
        monkeypatch,
        Migration(
            2,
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
