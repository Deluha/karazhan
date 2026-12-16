"""Moroes: the store, the only module that opens a SQLite connection or runs a statement."""

import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING

from karazhan._errors import ForeignFileError, TowerNeedsMigrationError, TowerTooNewError

if TYPE_CHECKING:
    # Only for annotations: the Tower class of _tower.py will import this module.
    from karazhan._tower import Layout

APPLICATION_ID = 0x4B5A484E  # "KZHN": tells a tower from any other SQLite file
BUSY_TIMEOUT_SECONDS = 5.0
BACKUP_TIME = "%Y%m%dT%H%M%SZ"
MIGRATION_NAME = re.compile(r"(\d{4})_[a-z0-9_]+\.sql")


@dataclass(frozen=True)
class Migration:
    """One schema step: the schema version it leads to, and its SQL."""

    version: int
    sql: str


@dataclass(frozen=True)
class Migrated:
    """What a migration did: the versions it went between and, when it ran, its backup."""

    from_version: int
    to_version: int
    backup: Path | None


def migrations() -> list[Migration]:
    """The schema steps shipped in ``_migrations/``, in order; the file number is the version."""
    found = []
    for entry in (resources.files("karazhan") / "_migrations").iterdir():
        matched = MIGRATION_NAME.fullmatch(entry.name)
        if matched:
            found.append(Migration(int(matched.group(1)), entry.read_text(encoding="utf-8")))
    found.sort(key=lambda migration: migration.version)
    if [migration.version for migration in found] != list(range(1, len(found) + 1)):
        raise RuntimeError("the migrations are not numbered 0001, 0002, ... without a gap")
    return found


def current_version() -> int:
    """The schema version this Karazhan builds and expects."""
    return migrations()[-1].version


def connect(database: Path) -> sqlite3.Connection:
    """Open a connection in autocommit mode: a transaction is only ever one this module begins."""
    connection = sqlite3.connect(database, timeout=BUSY_TIMEOUT_SECONDS, isolation_level=None)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _create_private(path: Path) -> None:
    """Create an empty file only its owner can read; SQLite copies its mode to -wal and -shm."""
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))


def schema_version(connection: sqlite3.Connection) -> int:
    return int(connection.execute("PRAGMA user_version").fetchone()[0])


def _check_identity(connection: sqlite3.Connection, layout: "Layout") -> None:
    """Refuse a database that is not a tower, or that a newer Karazhan wrote."""
    try:
        application_id = connection.execute("PRAGMA application_id").fetchone()[0]
    except sqlite3.OperationalError:
        raise
    except sqlite3.DatabaseError as error:
        raise ForeignFileError(f"{layout.database} is not a Karazhan tower: {error}") from error
    if application_id != APPLICATION_ID:
        raise ForeignFileError(f"{layout.database} is an SQLite file, but not a Karazhan tower")
    version = schema_version(connection)
    if version > current_version():
        raise TowerTooNewError(
            f"the tower {layout.database} has schema {version}, newer than the schema"
            f" {current_version()} this Karazhan knows; upgrade Karazhan"
        )


def open_tower(layout: "Layout") -> sqlite3.Connection:
    """Open the tower, refusing a foreign file or a schema newer than this Karazhan's.

    An older schema opens: ``require_current`` is what stops a command that needs the current one.
    """
    connection = connect(layout.database)
    try:
        _check_identity(connection, layout)
    except BaseException:
        connection.close()
        raise
    return connection


def require_current(connection: sqlite3.Connection, layout: "Layout") -> None:
    version = schema_version(connection)
    if version < current_version():
        raise TowerNeedsMigrationError(
            f"the tower {layout.database} has schema {version} and this Karazhan needs"
            f' {current_version()}; run "karazhan migrate"'
        )


@contextmanager
def _transaction(connection: sqlite3.Connection) -> Iterator[None]:
    """One ``BEGIN IMMEDIATE`` transaction: committed at the end of the block, else rolled back."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")


def _statements(sql: str) -> Iterator[str]:
    """The statements of a script, one by one: ``executescript`` would commit the transaction."""
    pending = ""
    for line in sql.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""
    if pending.strip():
        yield pending


def _apply(connection: sqlite3.Connection, step: Migration) -> None:
    with _transaction(connection):
        for statement in _statements(step.sql):
            connection.execute(statement)
        connection.execute(f"PRAGMA user_version = {step.version}")


def create_tower(layout: "Layout") -> None:
    """Create ``tower.db`` at the current schema.

    A crash half way leaves a file that ``migrate`` completes, as ``application_id`` is set first.
    """
    _create_private(layout.database)
    with closing(connect(layout.database)) as connection:
        connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        for step in migrations():
            _apply(connection, step)


def _backup(connection: sqlite3.Connection, layout: "Layout", version: int) -> Path:
    """Copy the tower with SQLite's backup API, which is consistent while others read it."""
    layout.backups.mkdir(mode=0o700, exist_ok=True)
    stamp = datetime.now(UTC).strftime(BACKUP_TIME)
    path = layout.backups / f"tower-v{version}-{stamp}.db"
    _create_private(path)
    with closing(sqlite3.connect(path)) as target:
        connection.backup(target)
    return path


def migrate_tower(connection: sqlite3.Connection, layout: "Layout") -> Migrated:
    """Bring the tower to the current schema, backing it up first; the caller holds the writer."""
    old = schema_version(connection)
    pending = [step for step in migrations() if step.version > old]
    if not pending:
        return Migrated(old, old, None)
    backup = _backup(connection, layout, old)
    for step in pending:
        _apply(connection, step)
    return Migrated(old, pending[-1].version, backup)
