"""Moroes: the store, the only module that opens a SQLite connection or runs a statement."""

import ctypes
import fnmatch
import functools
import itertools
import json
import logging
import os
import re
import sqlite3  # noqa: TID251 - Moroes is the store
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any

import karazhan
from karazhan._chunker import Passage
from karazhan._errors import (
    ForeignFileError,
    KarazhanError,
    SourceNotFoundError,
    TowerBusyError,
    TowerExistsError,
    TowerNeedsMigrationError,
    TowerTooNewError,
    UnsupportedSQLiteError,
    is_utf8,
    reason,
)

if TYPE_CHECKING:
    # For annotations only: _tower.py imports this module, so this one cannot import it back.
    from karazhan._tower import Layout

logger = logging.getLogger(__name__)

Connection = sqlite3.Connection  # for annotations elsewhere, which may not import sqlite3

APPLICATION_ID = 0x4B5A484E  # "KZHN": tells a tower from any other SQLite file
BUSY_TIMEOUT_SECONDS = 5.0
MINIMUM_SQLITE = (3, 37, 2)  # STRICT tables
MINIMUM_SQLITE_TEXT = ".".join(str(part) for part in MINIMUM_SQLITE)
BUSY_MESSAGE = "another process is using this tower; try again when it finishes"
BACKUP_TIME = "%Y%m%dT%H%M%SZ"
ISO_TIME = "%Y-%m-%dT%H:%M:%SZ"
# File systems where write-ahead logging is unsafe: it needs shared memory and working file locks.
NETWORK_FILESYSTEMS = frozenset(
    {"nfs", "nfs4", "cifs", "smb3", "smbfs", "sshfs", "fuse.sshfs", "9p"}
)
DRIVE_REMOTE = 4  # GetDriveTypeW
# The shape of meta.fingerprint, with nothing built yet; each phase that builds a part fills it in.
EMPTY_FINGERPRINT: dict[str, object] = {
    "parsers": {},
    "chunker": None,
    "tokenizer": None,
    "redaction": None,
    "embedding": None,
}
REQUIRED_META = ("created_at", "created_by", "last_written_by", "fingerprint")
MIGRATION_NAME = re.compile(r"(\d{4})_[a-z0-9_]+\.sql")
SEARCH_INDEX = "passages_fts"  # the FTS5 table of migration 0004
# Makes the index: the statement of migration 0004 as sqlite_schema keeps it, which a test pins.
# ``reindex`` must not take it from the file it is repairing.
INDEX_CREATE = (
    "CREATE VIRTUAL TABLE passages_fts USING fts5(\n"
    "  text, heading_path, title, path,\n"
    "  tokenize = 'porter unicode61 remove_diacritics 2'\n"
    ")"
)
INDEX_DAMAGED = "the search index is damaged"
# Fills the index from the passages stored: the statement of migration 0004, which a test pins.
INDEX_FILL = (
    "INSERT INTO passages_fts (rowid, text, heading_path, title, path)"
    " SELECT p.id, p.text, p.heading_path, d.title, d.path"
    " FROM passages p JOIN documents d ON d.id = p.document_id"
)


@dataclass(frozen=True)
class Migration:
    """One schema step: the schema version it leads to, its file's name and its SQL."""

    version: int
    name: str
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
            text = entry.read_text(encoding="utf-8")
            found.append(Migration(int(matched.group(1)), entry.name.removesuffix(".sql"), text))
    found.sort(key=lambda migration: migration.version)
    if [migration.version for migration in found] != list(range(1, len(found) + 1)):
        raise RuntimeError("the migrations are not numbered 0001, 0002, ... without a gap")
    return found


def current_version() -> int:
    """The schema version this Karazhan builds and expects."""
    return migrations()[-1].version


def _has_fts5() -> bool:
    with closing(sqlite3.connect(":memory:")) as connection:
        try:
            connection.execute("CREATE VIRTUAL TABLE probe USING fts5(text)")
        except sqlite3.OperationalError:
            return False
    return True


@functools.cache  # a pass is remembered for the process; a failure is checked again
def check_sqlite() -> None:
    """Fail with a clear message when this SQLite cannot run a tower."""
    if sqlite3.sqlite_version_info < MINIMUM_SQLITE:
        raise UnsupportedSQLiteError(
            f"SQLite {sqlite3.sqlite_version} is too old;"
            f" Karazhan needs {MINIMUM_SQLITE_TEXT} or later"
        )
    if not _has_fts5():
        raise UnsupportedSQLiteError(
            f"this SQLite ({sqlite3.sqlite_version}) was built without FTS5, which Karazhan needs;"
            " use a Python whose SQLite has it (python.org, a Linux distribution or Homebrew)"
        )


def _read_only_uri(database: Path) -> str:
    """The absolute path ``database`` as a ``file:`` URI that opens it for reading only."""
    uri = database.as_uri()  # percent-encodes "?", "#", "%" and spaces
    # A UNC path can come out with its server as the URI's host, which SQLite refuses: it takes the
    # share as part of the path, after an empty host.
    if not uri.startswith("file:///"):
        uri = "file:////" + uri.removeprefix("file://")
    return uri + "?mode=ro"


def _open(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    """Open a connection in autocommit mode: a transaction is only ever one this module begins."""
    check_sqlite()
    return sqlite3.connect(
        _read_only_uri(path) if read_only else path,
        timeout=BUSY_TIMEOUT_SECONDS,
        isolation_level=None,
        uri=read_only,
    )


def _path_matches(path: str, glob: str | None) -> bool:
    """The one path rule, for a search filter (as an SQL function) and for ``purge``: ``fnmatch``,
    case-sensitive."""
    return glob is not None and fnmatch.fnmatchcase(path, glob)


def _heading_holds(heading_path: str, text: str | None) -> bool:
    """Whether one heading of a stored ``heading_path`` holds ``text``, as an SQL function for
    ``purge``.

    The JSON array is decoded here: matched raw, its syntax (``", "``) and its escapes would count.
    """
    return text is not None and any(text in heading for heading in json.loads(heading_path))


def connect(database: Path, *, read_only: bool = False) -> sqlite3.Connection:
    connection = _open(database, read_only=read_only)
    connection.execute("PRAGMA foreign_keys = ON")
    # A deleted page is overwritten with zeros, so text that was removed (a document that changed, a
    # purge) does not stay readable in the file's free pages.
    connection.execute("PRAGMA secure_delete = ON")
    connection.create_function("karazhan_path_matches", 2, _path_matches, deterministic=True)
    connection.create_function("karazhan_heading_holds", 2, _heading_holds, deterministic=True)
    if read_only:
        connection.execute("PRAGMA query_only = ON")
    return connection


def _is_read_only(connection: sqlite3.Connection) -> bool:
    return bool(connection.execute("PRAGMA query_only").fetchone()[0])


def require_writable(connection: sqlite3.Connection, layout: "Layout") -> None:
    """Refuse a connection that was opened for reading only."""
    if _is_read_only(connection):
        raise KarazhanError(
            f"the tower {layout.database} is open read-only; open it without read_only=True to"
            " do this"
        )


@contextmanager
def _temporary_tables(connection: sqlite3.Connection) -> Iterator[None]:
    """Let the block create a temporary table on a read-only connection too.

    ``query_only`` forbids even that; ``mode=ro`` still keeps the tower from being written.
    """
    read_only = _is_read_only(connection)
    if read_only:
        connection.execute("PRAGMA query_only = OFF")
    try:
        yield
    finally:
        if read_only:
            connection.execute("PRAGMA query_only = ON")


def _is_busy(error: sqlite3.Error) -> bool:
    return getattr(error, "sqlite_errorcode", 0) & 0xFF in (
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
    )


# What a writer that was stopped can leave and a read-only connection cannot repair: a rollback
# journal to play back, or a write-ahead log to recover.
_NEEDS_RECOVERY = (sqlite3.SQLITE_READONLY_ROLLBACK, sqlite3.SQLITE_READONLY_RECOVERY)


@contextmanager
def guard(layout: "Layout", operation: str) -> Iterator[None]:
    """The boundary of the store: nothing from SQLite or the file system escapes it raw.

    Another process holding the tower becomes ``TowerBusyError``; any other SQLite or file system
    error becomes a ``KarazhanError`` that names the tower and what was being done to it.
    """
    try:
        yield
    except sqlite3.Error as error:
        if _is_busy(error):
            raise TowerBusyError(BUSY_MESSAGE) from error
        said = str(error)
        if getattr(error, "sqlite_errorcode", None) in _NEEDS_RECOVERY:
            said = 'a writer stopped before it finished; run "karazhan status" once to recover it'
        raise KarazhanError(f"cannot {operation} the tower {layout.database}: {said}") from error
    except OSError as error:
        raise KarazhanError(
            f"cannot {operation} the tower {layout.database}: {reason(error)}"
        ) from error


def _create_private(path: Path) -> None:
    """Create an empty file only its owner can read; SQLite copies its mode to -wal and -shm."""
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))


def _utc_now(form: str) -> str:
    return datetime.now(UTC).strftime(form)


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
    if version == 0:  # init builds a tower aside and moves it in, so this one is not ours to finish
        raise ForeignFileError(
            f"{layout.database} is a Karazhan file with no schema, so it is damaged;"
            ' remove it and run "karazhan init"'
        )
    refuse_newer(version, layout)


def refuse_newer(version: int, layout: "Layout") -> None:
    """Refuse a tower of a schema newer than this Karazhan's."""
    if version > current_version():
        raise TowerTooNewError(
            f"the tower {layout.database} has schema {version}, newer than the schema"
            f" {current_version()} this Karazhan knows; upgrade Karazhan"
        )


def open_tower(layout: "Layout", *, read_only: bool = False) -> sqlite3.Connection:
    """Open the tower, refusing a foreign file or a schema newer than this Karazhan's.

    An older schema opens: ``require_current`` is what stops a command that needs the current one.
    """
    connection = connect(layout.database, read_only=read_only)
    try:
        _check_identity(connection, layout)
    except BaseException:
        connection.close()
        raise
    return connection


def require_current(connection: sqlite3.Connection, layout: "Layout") -> None:
    """Refuse a tower of any schema but this Karazhan's: older, or migrated by a newer one since it
    was opened.
    """
    version = schema_version(connection)
    refuse_newer(version, layout)
    if version < current_version():
        raise TowerNeedsMigrationError(
            f"the tower {layout.database} has schema {version} and this Karazhan needs"
            f' {current_version()}; run "karazhan migrate"'
        )


@contextmanager
def _transaction(connection: sqlite3.Connection, begin: str = "BEGIN IMMEDIATE") -> Iterator[None]:
    """One transaction, ``BEGIN IMMEDIATE`` unless told: committed at the end of the block, else
    rolled back.
    """
    connection.execute(begin)
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        # A COMMIT that fails (a reader in the way, a full disk) leaves the transaction open, and
        # SQLite rolls back by itself after some other errors: roll back whatever is still open.
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


@contextmanager
def snapshot(connection: sqlite3.Connection) -> Iterator[None]:
    """One deferred read transaction: every read of the block sees the tower as of one moment.

    Without it each read is a transaction of its own, and a write committed in between (write-ahead
    logging lets one) shows a rewritten passage in its old and its new version at once. Inside a
    transaction that is already open, that one is the snapshot, and it is left open.
    """
    if connection.in_transaction:
        yield
        return
    with _transaction(connection, "BEGIN"):
        yield


def interrupt(connection: sqlite3.Connection) -> None:
    """Stop the statement that runs on ``connection``, which fails as "interrupted".

    The one call that another thread than the connection's may make. It stops no statement that
    starts when none is running.
    """
    connection.interrupt()


def recover(connection: sqlite3.Connection) -> None:
    """End the transaction that an interrupt left open: it can stop the ``ROLLBACK`` too, and every
    later read would then see the tower as of that moment. For the connection's own thread, once
    nothing interrupts it any more.
    """
    if connection.in_transaction:
        connection.execute("ROLLBACK")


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


def _apply(connection: sqlite3.Connection, step: Migration, backup: Path | None = None) -> None:
    """Run one migration in one transaction that also sets the schema version.

    Foreign keys are off meanwhile, as SQLite advises for a migration that rebuilds a table: with
    them on, dropping a parent table would delete the rows of its children. They cannot be switched
    inside a transaction, so this is done around it, and ``foreign_key_check`` before the commit
    makes sure the migration left no row without its parent.
    """
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        with _transaction(connection):
            for statement in _statements(step.sql):
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {step.version}")
            orphans = connection.execute("PRAGMA foreign_key_check").fetchall()
            if orphans:
                raise sqlite3.IntegrityError(
                    f"foreign_key_check found {len(orphans)} rows without a parent"
                )
    except sqlite3.Error as error:
        if _is_busy(error):
            raise
        saved = f"; the backup is at {backup}" if backup else ""
        raise KarazhanError(
            f"migration {step.name} failed: {error}; the tower is left at schema"
            f" {step.version - 1}, as the transaction was rolled back{saved}"
        ) from error
    finally:
        connection.execute("PRAGMA foreign_keys = ON")


@contextmanager
def _write_lock(layout: "Layout") -> Iterator[None]:
    """Hold an exclusive transaction on ``write.lock``, a small SQLite file of its own.

    The operating system releases the lock when the process dies, so a crash never wedges the tower.
    A second writer waits for the busy timeout and then gives up with a busy error, which ``guard``
    turns into ``TowerBusyError``.
    """
    with suppress(FileExistsError):
        _create_private(layout.write_lock)
    with closing(_open(layout.write_lock)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError:
            raise
        except sqlite3.DatabaseError as error:  # not a database: something else wrote to the file
            raise KarazhanError(
                f"{layout.write_lock} is damaged ({error}); remove it and try again"
            ) from error
        yield


def _read_mountinfo() -> str:
    try:
        return Path("/proc/self/mountinfo").read_text(encoding="utf-8")
    except OSError:
        return ""


def _filesystem_of(path: Path, mountinfo: str) -> str | None:
    """The type of the file system holding ``path``, from the text of ``/proc/self/mountinfo``.

    The deepest mount point that contains the path wins, and a later mount hides an earlier one.
    """
    best, found = -1, None
    for line in mountinfo.splitlines():
        before, separator, after = line.partition(" - ")
        fields = before.split()
        if not separator or len(fields) < 5 or not after:
            continue
        # The kernel writes a space, a tab or a backslash in a mount point as an octal escape.
        mount_point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
        depth = len(Path(mount_point).parts)
        if path.is_relative_to(mount_point) and depth >= best:
            best, found = depth, after.split()[0]
    return found


def _is_unc_drive(drive: str) -> bool:
    r"""Whether a Windows drive is a share (``\\server\share``), not a local ``\\?\C:``."""
    return drive.startswith("\\\\") and not re.match(r"\\\\[?.]\\[A-Za-z]:", drive)


def network_filesystem(path: Path) -> str | None:
    """The kind of network file system holding ``path``, or None.

    Best effort, and None also where it cannot tell: macOS is not checked. Write-ahead logging needs
    shared memory and working file locks, which a network file system does not promise.
    """
    path = path.resolve()
    kind: str | None = None
    if sys.platform == "linux":
        filesystem = _filesystem_of(path, _read_mountinfo())
        kind = filesystem if filesystem in NETWORK_FILESYSTEMS else None
    elif sys.platform == "win32":  # pragma: no cover - runs on Windows only
        if _is_unc_drive(path.drive):
            kind = "network share"
        elif ctypes.windll.kernel32.GetDriveTypeW(path.drive + "\\") == DRIVE_REMOTE:
            kind = "network drive"
    return kind


def wanted_journal_mode(layout: "Layout", configured: str) -> str:
    """The journal mode the configuration asks for in this place: ``wal`` or ``delete``.

    ``auto`` is ``wal``, unless the tower is on a network file system.
    """
    if configured == "auto":
        return "delete" if network_filesystem(layout.directory) else "wal"
    return configured


def journal_mode_ok(configured: str, wanted: str, actual: str) -> bool:
    """Whether a tower in the ``actual`` journal mode needs no switch to meet the configuration.

    Under ``auto`` a rollback journal always passes: SQLite may have refused write-ahead logging
    here, and ``auto`` moves a tower out of write-ahead logging (on a network drive) but never
    into it. ``journal_mode = "wal"`` is how a tower is moved into it.
    """
    return actual == wanted or (configured == "auto" and actual == "delete")


def _switch_journal_mode(
    connection: sqlite3.Connection, layout: "Layout", configured: str, mode: str
) -> None:
    """Switch to ``mode``, which needs the other processes out of the way.

    Out of write-ahead logging, every other process must have closed the tower; into it, none may
    be reading just then. When that is not so, ``auto`` keeps the mode it has and warns, and an
    explicit mode fails with a busy error.
    """
    try:
        actual = connection.execute(f"PRAGMA journal_mode = {mode}").fetchone()[0]
    except sqlite3.OperationalError as error:
        if not _is_busy(error):
            raise
        if configured != "auto":
            raise TowerBusyError(
                f"cannot switch the tower to journal_mode {mode} while another process has it"
                " open; try again when it finishes"
            ) from error
        logger.warning(
            "the tower stays in %s mode: another process has it open",
            current_journal_mode(connection),
        )
        return
    if mode == "wal" and actual != "wal" and configured == "wal":
        raise KarazhanError(
            f"write-ahead logging is not available in {layout.directory}; set journal_mode to"
            ' "auto" or "delete"'
        )


def apply_journal_mode(connection: sqlite3.Connection, layout: "Layout", configured: str) -> None:
    """Bring an existing tower's journal mode to the configured one, if it is not there already."""
    wanted = wanted_journal_mode(layout, configured)
    if not journal_mode_ok(configured, wanted, current_journal_mode(connection)):
        _switch_journal_mode(connection, layout, configured, wanted)


def _written_by() -> str:
    return f"karazhan {karazhan.__version__}"


def _upsert_meta(connection: sqlite3.Connection, rows: dict[str, str]) -> None:
    """Write ``meta`` rows; the caller holds a transaction."""
    connection.executemany(
        "INSERT INTO meta (key, value) VALUES (?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        rows.items(),
    )


def _set_meta(connection: sqlite3.Connection, rows: dict[str, str]) -> None:
    with _transaction(connection):
        _upsert_meta(connection, rows)


def _checkpoint(connection: sqlite3.Connection) -> bool:
    """Fold the write-ahead log into the database and empty it; say whether it all was.

    Best effort: a reader that is still reading holds part of the log, and the next write command
    folds it instead. In a rollback journal there is no log, and the answer is yes.
    """
    busy, _log, _moved = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    return bool(busy == 0)


def create_tower(layout: "Layout", journal_mode: str) -> None:
    """Create ``tower.db`` at the current schema, with its ``meta`` rows, all or nothing.

    The tower is built in ``tower.db.new`` under the write lock and moved into place at the end, so
    a crash leaves no ``tower.db`` at all, never a half-made one. The next ``init`` clears what a
    crash left behind.
    """
    with _write_lock(layout):
        if layout.database.exists():  # another init finished while this one waited for the lock
            raise TowerExistsError(layout.directory)
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(f"{layout.staging}{suffix}").unlink(missing_ok=True)
        _create_private(layout.staging)
        with closing(connect(layout.staging)) as connection:
            connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            # A new tower starts in a rollback journal, so this is no existing tower's switch.
            wanted = wanted_journal_mode(layout, journal_mode)
            _switch_journal_mode(connection, layout, journal_mode, wanted)
            for step in migrations():
                _apply(connection, step)
            _set_meta(
                connection,
                {
                    "created_at": _utc_now(ISO_TIME),
                    "created_by": _written_by(),
                    "last_written_by": _written_by(),
                    "fingerprint": json.dumps(EMPTY_FINGERPRINT),
                },
            )
            _checkpoint(connection)
        os.replace(layout.staging, layout.database)


@contextmanager
def write_session(
    layout: "Layout", connection: sqlite3.Connection, journal_mode: str
) -> Iterator[None]:
    """The one writer: hold the lock for a write command's whole run, on the caller's connection.

    The caller's own connection does the work, so the journal switch has no other connection of
    this process to wait for. The caller sees to the schema: a tower of an older schema is only
    for the migration. When the block ends without an error the tower records who wrote it, then
    the log is checkpointed. A read-only connection is refused before the lock file is touched.
    """
    require_writable(connection, layout)
    with _write_lock(layout):
        apply_journal_mode(connection, layout, journal_mode)
        yield
        try:
            _set_meta(connection, {"last_written_by": _written_by()})
        except sqlite3.OperationalError as error:
            if not _is_busy(error):
                raise
            # The work is committed: its result must not be lost for want of a stamp.
            logger.warning("the tower was written, but who wrote it could not be recorded: busy")
        _checkpoint(connection)


def _backup(connection: sqlite3.Connection, layout: "Layout", version: int) -> Path:
    """Copy the tower with SQLite's backup API, which is consistent while others read it.

    Two backups in one second (a migration that failed, then retried) get different names.
    """
    layout.backups.mkdir(mode=0o700, exist_ok=True)
    stem = f"tower-v{version}-{_utc_now(BACKUP_TIME)}"
    for attempt in itertools.count(1):
        path = layout.backups / (f"{stem}.db" if attempt == 1 else f"{stem}-{attempt}.db")
        try:
            _create_private(path)
        except FileExistsError:
            continue
        break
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
        _apply(connection, step, backup)
    return Migrated(old, pending[-1].version, backup)


def sqlite_version() -> str:
    return sqlite3.sqlite_version


def read_meta(connection: sqlite3.Connection) -> dict[str, str]:
    return dict(connection.execute("SELECT key, value FROM meta").fetchall())


def _parse_fingerprint(text: str) -> dict[str, object]:
    document = json.loads(text)
    if not isinstance(document, dict):
        raise ValueError("it is not a JSON object")
    return document


def read_fingerprint(connection: sqlite3.Connection, layout: "Layout") -> dict[str, object]:
    """What the tower was built with, from ``meta.fingerprint``; a damaged row is an error."""
    text = read_meta(connection).get("fingerprint")
    if text is None:
        raise KarazhanError(f"the tower {layout.database} has no 'fingerprint' row in meta")
    try:
        return _parse_fingerprint(text)
    except ValueError as error:
        raise KarazhanError(
            f"the tower {layout.database} has a damaged 'fingerprint' row in meta: {error}"
        ) from error


def meta_problems(connection: sqlite3.Connection) -> list[str]:
    """What is wrong with the ``meta`` rows every tower has; empty when nothing is."""
    try:
        rows = read_meta(connection)
    except sqlite3.OperationalError as error:
        if "no such table" not in str(error):
            raise
        return ["no meta table"]
    problems = [f"no {key!r} row" for key in REQUIRED_META if key not in rows]
    if "fingerprint" in rows:
        try:
            _parse_fingerprint(rows["fingerprint"])
        except ValueError as error:
            problems.append(f"the 'fingerprint' row is damaged: {error}")
    return problems


def passage_count(connection: sqlite3.Connection) -> int:
    """How many passages the tower holds."""
    return int(connection.execute("SELECT count(*) FROM passages").fetchone()[0])


def document_paths(connection: sqlite3.Connection) -> set[tuple[str, str]]:
    """Every document of the tower, as its source's name and its path in the source."""
    rows = connection.execute(
        "SELECT s.name, d.path FROM documents d JOIN sources s ON s.id = d.source_id"
    )
    return {(name, path) for name, path in rows}


@dataclass(frozen=True)
class CitedDocument:
    """A document a citation names, as stored with its source.

    ``synced_at`` and ``content_hash`` are the document's, ``revision`` and ``revision_dirty`` the
    source's.
    """

    id: int
    source: str
    path: str
    title: str
    content_hash: str
    synced_at: str
    revision: str | None
    revision_dirty: bool | None


@dataclass(frozen=True)
class ReadPassage:
    """A passage as reading a document needs it; ``heading_path`` is the JSON text it is stored
    with and ``ordinal`` its place in the document, counted from 0.
    """

    ordinal: int
    heading_path: str
    start_line: int
    end_line: int
    text: str


def documents_named(connection: sqlite3.Connection, name: str) -> list[CitedDocument]:
    """Every document that ``name`` names as ``SOURCE/PATH``, by source. A source's name may hold
    ``/``, so there can be more than one. ``name`` must be UTF-8.
    """
    rows = connection.execute(
        "SELECT d.id, s.name, d.path, d.title, d.content_hash, d.synced_at, s.revision,"
        " s.revision_dirty FROM sources s JOIN documents d ON d.source_id = s.id"
        " AND d.path = substr(:name, length(s.name) + 2)"
        " WHERE substr(:name, 1, length(s.name) + 1) = s.name || '/' ORDER BY s.name",
        {"name": name},
    )
    return [
        CitedDocument(
            id=id_,
            source=source,
            path=path,
            title=title,
            content_hash=content_hash,
            synced_at=synced_at,
            revision=revision,
            revision_dirty=None if dirty is None else bool(dirty),
        )
        for id_, source, path, title, content_hash, synced_at, revision, dirty in rows
    ]


def document_passages(connection: sqlite3.Connection, document_id: int) -> list[ReadPassage]:
    """The passages of a document, in order, with their text."""
    rows = connection.execute(
        "SELECT ordinal, heading_path, start_line, end_line, text FROM passages"
        " WHERE document_id = ? ORDER BY ordinal",
        (document_id,),
    )
    return [ReadPassage(*row) for row in rows]


def counts(connection: sqlite3.Connection) -> tuple[int, int, int]:
    """How many sources, documents and passages the tower holds."""
    sources, documents, passages = connection.execute(
        "SELECT (SELECT count(*) FROM sources), (SELECT count(*) FROM documents),"
        " (SELECT count(*) FROM passages)"
    ).fetchone()
    return int(sources), int(documents), int(passages)


@dataclass(frozen=True)
class SourceRow:
    """A registered source with the documents and passages it holds."""

    name: str
    kind: str
    location: str
    documents: int
    passages: int
    added_at: str
    synced_at: str | None
    revision: str | None
    revision_dirty: bool | None


SOURCE_SELECT = (
    "SELECT s.name, s.kind, s.location, s.added_at, s.synced_at, s.revision, s.revision_dirty,"
    " (SELECT count(*) FROM documents d WHERE d.source_id = s.id),"
    " (SELECT count(*) FROM passages p JOIN documents d ON d.id = p.document_id"
    "  WHERE d.source_id = s.id)"
    " FROM sources s"
)


def _source_rows(connection: sqlite3.Connection, where: str, *values: str) -> list[SourceRow]:
    # A name that is not UTF-8 (a lone surrogate from the command line) cannot be bound, and no
    # source holds one: the one place every lookup by name or location passes.
    if not all(is_utf8(value) for value in values):
        return []
    rows = connection.execute(f"{SOURCE_SELECT} {where} ORDER BY s.name", values)
    return [
        SourceRow(
            name=name,
            kind=kind,
            location=location,
            documents=documents,
            passages=passages,
            added_at=added_at,
            synced_at=synced_at,
            revision=revision,
            revision_dirty=None if dirty is None else bool(dirty),
        )
        for name, kind, location, added_at, synced_at, revision, dirty, documents, passages in rows
    ]


def list_sources(connection: sqlite3.Connection) -> list[SourceRow]:
    """Every registered source, by name."""
    return _source_rows(connection, "")


def add_source(connection: sqlite3.Connection, name: str, kind: str, location: Path) -> SourceRow:
    """Register a source; the caller holds the writer, so the checks cannot race another add.

    The revision and the sync time stay empty until a sync sets them.
    """
    with _transaction(connection):
        if _source_rows(connection, "WHERE s.name = ?", name):
            raise KarazhanError(
                f"a source named {name!r} already exists; choose another name with --name"
            )
        _require_free_location(connection, location)
        connection.execute(
            "INSERT INTO sources (name, kind, location, added_at) VALUES (?, ?, ?, ?)",
            (name, kind, str(location), _utc_now(ISO_TIME)),
        )
        return _source_rows(connection, "WHERE s.name = ?", name)[0]


def _no_such_source(name: str) -> SourceNotFoundError:
    return SourceNotFoundError(
        f'no source named {name!r}; "karazhan source list" shows the sources'
    )


def _require_free_location(connection: sqlite3.Connection, location: Path) -> None:
    taken = _source_rows(connection, "WHERE s.location = ?", str(location))
    if taken:
        raise KarazhanError(f"{location} is already the source {taken[0].name!r}")


def source_named(connection: sqlite3.Connection, name: str) -> SourceRow:
    """The source of that name; ``SourceNotFoundError`` when there is none."""
    found = _source_rows(connection, "WHERE s.name = ?", name)
    if not found:
        raise _no_such_source(name)
    return found[0]


def move_source(connection: sqlite3.Connection, name: str, location: Path) -> SourceRow:
    """Store a new location for a source, which keeps all it holds; the caller holds the writer."""
    with _transaction(connection):
        source_named(connection, name)
        _require_free_location(connection, location)
        connection.execute("UPDATE sources SET location = ? WHERE name = ?", (str(location), name))
        # No file has this time, so the next sync reads and compares each one: a size and time that
        # agree with the stored ones say nothing of another folder's files (an extracted archive
        # gives every file one time).
        connection.execute(
            "UPDATE documents SET modified_ns = -1"
            " WHERE source_id = (SELECT id FROM sources WHERE name = ?)",
            (name,),
        )
        return source_named(connection, name)


def remove_source(connection: sqlite3.Connection, name: str) -> SourceRow:
    """Remove a source and, by cascade, its documents and passages; return what it held."""
    with _transaction(connection):
        removed = source_named(connection, name)
        connection.execute("DELETE FROM sources WHERE name = ?", (name,))
        return removed


@dataclass(frozen=True)
class PurgePlan:
    """What a purge removes: the sources it touches, its documents by source and path, passages."""

    sources: tuple[str, ...]
    documents: tuple[tuple[str, str], ...]
    passages: int


PURGE_BUSY = "another process is using the tower, so nothing was purged; try again when it finishes"
PURGE_INCOMPLETE = (
    "the rows were removed, but another process is reading the tower, so the removed text may"
    ' remain in its file; run a command that writes, such as "karazhan sync", once it has finished'
)
PURGE_CHANGED = "the tower changed while waiting for the answer; nothing was purged, run it again"


def _purge_matches(
    connection: sqlite3.Connection, source: str | None, path: str | None, text: str | None
) -> tuple[PurgePlan, list[int]]:
    """The plan and the ids of its documents: ``path`` is an ``fnmatch`` glob on the relative path.

    The text is looked for in a document's title, the text of its passages and each of their
    headings; never in its path, though the title of a document that names none is its file name. It
    is matched by ``instr`` and ``in`` on the value itself, never by building a pattern from it, so
    it is a literal and a case-sensitive one. An unknown source is an error.
    """
    if source is not None and not _source_rows(connection, "WHERE s.name = ?", source):
        raise _no_such_source(source)
    rows = connection.execute(
        "SELECT d.id, s.name, d.path, (SELECT count(*) FROM passages p WHERE p.document_id = d.id)"
        " FROM documents d JOIN sources s ON s.id = d.source_id"
        " WHERE (:source IS NULL OR s.name = :source)"
        " AND (:text IS NULL OR instr(d.title, :text) > 0"
        "  OR EXISTS (SELECT 1 FROM passages p WHERE p.document_id = d.id"
        "   AND (instr(p.text, :text) > 0 OR karazhan_heading_holds(p.heading_path, :text))))"
        " ORDER BY s.name, d.path",
        {"source": source, "text": text},
    ).fetchall()
    found = [row for row in rows if path is None or _path_matches(row[2], path)]
    sources = (source,) if source and path is None and text is None else ()
    return (
        PurgePlan(
            sources=sources or tuple(dict.fromkeys(row[1] for row in found)),
            documents=tuple((row[1], row[2]) for row in found),
            passages=sum(row[3] for row in found),
        ),
        [row[0] for row in found],
    )


def purge_plan(
    connection: sqlite3.Connection, source: str | None, path: str | None, text: str | None
) -> PurgePlan:
    """What ``purge`` would remove, writing nothing."""
    return _purge_matches(connection, source, path, text)[0]


def _scrub(connection: sqlite3.Connection) -> bool:
    """Make the file itself forget what was deleted, and say whether it did.

    ``secure_delete`` zeroes a page when its row goes, but in write-ahead logging the file still
    holds the old page until a checkpoint copies the new one over it, and the freed pages stay in
    the file until ``VACUUM`` rebuilds it. A reader in the way (a rollback journal needs the whole
    file, a checkpoint waits for readers) leaves the work undone: the answer is no. The search
    index is not merged here: ``purge`` does that in its transaction, because no later command
    would, and a command that writes does finish what this leaves.
    """
    try:
        _checkpoint(connection)
        connection.execute("VACUUM")  # cannot run inside a transaction
    except sqlite3.OperationalError as error:
        if not _is_busy(error):
            raise
        return False
    return _checkpoint(connection)


def purge(
    connection: sqlite3.Connection,
    source: str | None,
    path: str | None,
    text: str | None,
    expected: PurgePlan | None,
) -> PurgePlan:
    """Remove the documents a selection finds (a source alone: the source with all it holds).

    The selection is made again inside the write transaction, and when ``expected`` is given and
    differs, nothing is removed: what was shown to be confirmed is what goes. The caller holds the
    writer. A purge that removes something also merges the search index (FTS5 ``optimize``), in
    the same transaction: the segments still hold the terms of the deleted passages, and a
    second purge would match nothing, so a merge refused after the commit would be lost for good.
    When the transaction is refused, nothing is purged (``TowerBusyError``). Then the file is
    scrubbed, and ``KarazhanError`` says when a reader prevented that. The index's own
    ``secure-delete`` option needs SQLite 3.42, newer than the floor.
    """
    try:
        with _transaction(connection):
            plan, ids = _purge_matches(connection, source, path, text)
            if expected is not None and plan != expected:
                raise KarazhanError(PURGE_CHANGED)
            if source is not None and path is None and text is None:
                connection.execute("DELETE FROM sources WHERE name = ?", (source,))
            else:
                connection.executemany(
                    "DELETE FROM documents WHERE id = ?", [(id_,) for id_ in ids]
                )
            if plan.sources:
                connection.execute("INSERT INTO passages_fts (passages_fts) VALUES ('optimize')")
    except sqlite3.OperationalError as error:
        if not _is_busy(error):
            raise
        raise TowerBusyError(PURGE_BUSY) from error
    if plan.sources and not _scrub(connection):
        raise KarazhanError(PURGE_INCOMPLETE)
    return plan


@dataclass(frozen=True)
class SyncSource:
    """A registered source as a sync needs it: where it is and which kind reads it."""

    id: int
    name: str
    kind: str
    location: Path


def sync_sources(connection: sqlite3.Connection, names: Sequence[str] | None) -> list[SyncSource]:
    """The sources to sync: all by name, or those ``names`` give, in that order, each once.

    An unknown name is an error, raised before anything is written.
    """
    rows = connection.execute("SELECT id, name, kind, location FROM sources ORDER BY name")
    found = {name: SyncSource(id, name, kind, Path(location)) for id, name, kind, location in rows}
    if names is None:
        return list(found.values())
    for name in names:
        if name not in found:
            raise _no_such_source(name)
    return [found[name] for name in dict.fromkeys(names)]


@dataclass(frozen=True)
class StoredDocument:
    """What the tower holds of a document, to decide whether the file changed."""

    id: int
    path: str
    title: str
    content_hash: str
    size: int
    modified_ns: int
    parser: str
    parser_version: int
    chunker_version: int
    synced_at: str
    encoding: str
    redaction_version: str
    passages: int


@dataclass(frozen=True)
class StoredPassage:
    """What the tower holds of a passage, to keep its row when the passage is unchanged."""

    id: int
    ordinal: int
    start_line: int
    end_line: int
    content_hash: str


@dataclass(frozen=True)
class DocumentRecord:
    """What a sync writes of a document, besides its passages."""

    path: str
    content_hash: str
    size: int
    modified_ns: int
    parser: str
    parser_version: int
    chunker_version: int
    title: str
    encoding: str
    redaction_version: str


def stored_documents(connection: sqlite3.Connection, source_id: int) -> dict[str, StoredDocument]:
    """The documents of a source, by path."""
    rows = connection.execute(
        "SELECT d.id, d.path, d.title, d.content_hash, d.size, d.modified_ns, d.parser,"
        " d.parser_version,"
        " d.chunker_version, d.synced_at, d.encoding, d.redaction_version,"
        " (SELECT count(*) FROM passages p WHERE p.document_id = d.id)"
        " FROM documents d WHERE d.source_id = ?",
        (source_id,),
    )
    return {row[1]: StoredDocument(*row) for row in rows}


def stored_passages(connection: sqlite3.Connection, document_id: int) -> list[StoredPassage]:
    """The passages of a document, in order."""
    rows = connection.execute(
        "SELECT id, ordinal, start_line, end_line, content_hash FROM passages"
        " WHERE document_id = ? ORDER BY ordinal",
        (document_id,),
    )
    return [StoredPassage(*row) for row in rows]


def storable(text: str) -> str:
    """``text`` as UTF-8 holds it: a lone surrogate (an escape in a docstring) becomes ``?``."""
    return text if text.isascii() else text.encode("utf-8", "replace").decode("utf-8")


def _passage_row(document_id: int, passage: Passage) -> tuple[object, ...]:
    heading_path = json.dumps(list(passage.heading_path), ensure_ascii=False)
    return (
        document_id,
        passage.ordinal,
        storable(heading_path),
        passage.start_line,
        passage.end_line,
        storable(passage.text),
        passage.content_hash,
    )


def _insert_passages(
    connection: sqlite3.Connection, document_id: int, passages: Sequence[Passage]
) -> None:
    connection.executemany(
        "INSERT INTO passages"
        " (document_id, ordinal, heading_path, start_line, end_line, text, content_hash)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        [_passage_row(document_id, passage) for passage in passages],
    )


def add_document(
    connection: sqlite3.Connection,
    source_id: int,
    record: DocumentRecord,
    passages: Sequence[Passage],
) -> None:
    """Insert a document with all its passages, in one transaction."""
    with _transaction(connection):
        row = connection.execute(
            "INSERT INTO documents (source_id, path, content_hash, size, modified_ns, parser,"
            " parser_version, chunker_version, synced_at, title, encoding, redaction_version)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (
                source_id,
                record.path,
                record.content_hash,
                record.size,
                record.modified_ns,
                record.parser,
                record.parser_version,
                record.chunker_version,
                _utc_now(ISO_TIME),
                storable(record.title),
                record.encoding,
                record.redaction_version,
            ),
        ).fetchone()
        _insert_passages(connection, row[0], passages)


def rewrite_document(
    connection: sqlite3.Connection,
    document_id: int,
    record: DocumentRecord,
    moved: Sequence[tuple[int, Passage]],
    inserted: Sequence[Passage],
    dropped: Sequence[int],
    retitled: Sequence[int],
) -> None:
    """Replace what a document holds, in one transaction that keeps the rows of unchanged passages.

    ``moved`` pairs a kept passage's row with its passage, whose ordinal or lines changed;
    ``inserted`` are the new passages and ``dropped`` the rows of the passages that are gone.
    ``retitled`` are kept rows whose vector the new title makes wrong: their vectors are dropped.
    A dropped passage takes its vector with it, by cascade.
    """
    with _transaction(connection):
        connection.execute(
            "UPDATE documents SET path = ?, content_hash = ?, size = ?, modified_ns = ?,"
            " parser = ?, parser_version = ?, chunker_version = ?, synced_at = ?, title = ?,"
            " encoding = ?, redaction_version = ? WHERE id = ?",
            (
                record.path,
                record.content_hash,
                record.size,
                record.modified_ns,
                record.parser,
                record.parser_version,
                record.chunker_version,
                _utc_now(ISO_TIME),
                storable(record.title),
                record.encoding,
                record.redaction_version,
                document_id,
            ),
        )
        connection.executemany("DELETE FROM passages WHERE id = ?", [(row,) for row in dropped])
        connection.executemany(
            "DELETE FROM vectors WHERE passage_id = ?", [(row,) for row in retitled]
        )
        # Park the rows that move below zero first: renumbering must never meet another row's
        # ordinal, as (document_id, ordinal) is unique.
        connection.executemany(
            "UPDATE passages SET ordinal = -ordinal - 1 WHERE id = ?", [(row,) for row, _ in moved]
        )
        connection.executemany(
            "UPDATE passages SET ordinal = ?, start_line = ?, end_line = ? WHERE id = ?",
            [(p.ordinal, p.start_line, p.end_line, row) for row, p in moved],
        )
        _insert_passages(connection, document_id, inserted)


def restat_document(
    connection: sqlite3.Connection, document_id: int, size: int, modified_ns: int
) -> None:
    """Record new stat data for a document whose content is the one stored."""
    with _transaction(connection):
        connection.execute(
            "UPDATE documents SET size = ?, modified_ns = ?, synced_at = ? WHERE id = ?",
            (size, modified_ns, _utc_now(ISO_TIME), document_id),
        )


def finish_source(
    connection: sqlite3.Connection,
    source_id: int,
    removed: Sequence[int],
    revision: str | None,
    revision_dirty: bool | None,
) -> None:
    """Remove the documents that left the source and record where the source was read: one go."""
    with _transaction(connection):
        connection.executemany("DELETE FROM documents WHERE id = ?", [(row,) for row in removed])
        connection.execute(
            "UPDATE sources SET revision = ?, revision_dirty = ?, synced_at = ? WHERE id = ?",
            (
                revision,
                None if revision_dirty is None else int(revision_dirty),
                _utc_now(ISO_TIME),
                source_id,
            ),
        )


def write_fingerprint(connection: sqlite3.Connection, fingerprint: dict[str, object]) -> None:
    """Record what the tower is built with, in ``meta.fingerprint``."""
    _set_meta(connection, {"fingerprint": json.dumps(fingerprint)})


@dataclass(frozen=True)
class PendingPassage:
    """A passage that has no vector yet, with what the text to embed is made of.

    ``heading_path`` is the JSON text the passage is stored with.
    """

    id: int
    title: str
    path: str
    heading_path: str
    text: str


def unembedded_count(connection: sqlite3.Connection) -> int:
    """How many passages have no vector."""
    row = connection.execute(
        "SELECT count(*) FROM passages p"
        " WHERE NOT EXISTS (SELECT 1 FROM vectors v WHERE v.passage_id = p.id)"
    ).fetchone()
    return int(row[0])


def unembedded_passages(
    connection: sqlite3.Connection, after: int, limit: int
) -> list[PendingPassage]:
    """The first ``limit`` passages past the id ``after`` that have no vector, in id order.

    ``CROSS JOIN`` keeps ``passages`` the outer table, so the rows are read in id order and the
    read stops at the limit. The rows are all fetched, so no read stays open after it.
    """
    rows = connection.execute(
        "SELECT p.id, d.title, d.path, p.heading_path, p.text FROM passages p"
        " CROSS JOIN documents d ON d.id = p.document_id"
        " WHERE p.id > ? AND NOT EXISTS (SELECT 1 FROM vectors v WHERE v.passage_id = p.id)"
        " ORDER BY p.id LIMIT ?",
        (after, limit),
    )
    return [PendingPassage(*row) for row in rows.fetchall()]


def add_vectors(
    connection: sqlite3.Connection,
    rows: Sequence[tuple[int, bool, bytes]],
    fingerprint: dict[str, object] | None,
) -> None:
    """Store a batch of vectors, each a passage's id, whether its text was cut and its bytes, in
    one transaction; with ``fingerprint``, the transaction records it too.
    """
    with _transaction(connection):
        connection.executemany(
            "INSERT INTO vectors (passage_id, truncated, vector) VALUES (?, ?, ?)",
            [(passage, int(truncated), vector) for passage, truncated, vector in rows],
        )
        if fingerprint is not None:
            _upsert_meta(connection, {"fingerprint": json.dumps(fingerprint)})


def drop_vectors(connection: sqlite3.Connection, fingerprint: dict[str, object]) -> None:
    """Delete every vector and record ``fingerprint``, in one transaction."""
    with _transaction(connection):
        connection.execute("DELETE FROM vectors")
        _upsert_meta(connection, {"fingerprint": json.dumps(fingerprint)})


def vector_counts(connection: sqlite3.Connection) -> tuple[int, int]:
    """How many vectors the tower holds, and how many of them are of a text that was cut."""
    vectors, truncated = connection.execute(
        "SELECT count(*), coalesce(sum(truncated), 0) FROM vectors"
    ).fetchone()
    return int(vectors), int(truncated)


def has_vectors(connection: sqlite3.Connection) -> bool:
    """Whether the tower holds any vector; unlike ``vector_counts`` it reads one row at most."""
    return bool(connection.execute("SELECT EXISTS (SELECT 1 FROM vectors)").fetchone()[0])


def change_marker(connection: sqlite3.Connection) -> tuple[int, int]:
    """A mark that is another one after the tower was written to: what another connection
    committed shows in ``PRAGMA data_version``, what this one wrote in its count of changed rows.

    Read within a snapshot, it is the mark of what the snapshot shows.
    """
    version = connection.execute("PRAGMA data_version").fetchone()[0]
    return int(version), connection.total_changes


def vector_rows(connection: sqlite3.Connection) -> sqlite3.Cursor:
    """Every passage's id with the bytes of its vector, in id order, as they are asked for."""
    return connection.execute("SELECT passage_id, vector FROM vectors ORDER BY passage_id")


def misshapen_vectors(connection: sqlite3.Connection, size: int) -> int:
    """How many vectors are not ``size`` bytes long."""
    row = connection.execute(
        "SELECT count(*) FROM vectors WHERE length(vector) != ?", (size,)
    ).fetchone()
    return int(row[0])


def stale_documents(
    connection: sqlite3.Connection,
    parser_versions: Mapping[str, int],
    chunker_version: int,
    redaction_version: str,
) -> int:
    """How many documents were built by a parser, chunker or redaction other than the current one's.

    ``parser_versions`` maps each registered parser to its current version: a document of a parser
    that is not there, or of another version, is stale, as is one chunked by another chunker or
    redacted by another ruleset.
    """
    groups = connection.execute(
        "SELECT parser, parser_version, chunker_version, redaction_version, count(*) FROM documents"
        " GROUP BY parser, parser_version, chunker_version, redaction_version"
    )
    return sum(
        count
        for parser, parser_version, chunked_with, redacted_with, count in groups
        if parser_versions.get(parser) != parser_version
        or chunked_with != chunker_version
        or redacted_with != redaction_version
    )


# Database errors that say the file cannot be read or written now, not that it is damaged.
_NOT_DAMAGE = frozenset(
    {
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_IOERR,
        sqlite3.SQLITE_CANTOPEN,
        sqlite3.SQLITE_FULL,
        sqlite3.SQLITE_INTERRUPT,
        sqlite3.SQLITE_READONLY,
    }
)


def _is_damage(error: sqlite3.DatabaseError) -> bool:
    if isinstance(error, sqlite3.ProgrammingError):  # a mistake of the caller: a closed connection
        return False
    return getattr(error, "sqlite_errorcode", 0) & 0xFF not in _NOT_DAMAGE


def integrity_problems(connection: sqlite3.Connection) -> list[str]:
    """What ``PRAGMA integrity_check`` found; empty when the database is sound.

    A badly damaged file makes SQLite raise instead of list its problems; that is a finding too.
    A newer SQLite has the check connect the FTS5 table, so damage there makes it raise without
    saying where: the tables are then checked one by one, and it is the index's when every
    ordinary one, its shadow tables among them, is sound.
    """
    try:
        with snapshot(connection):
            # A connection that searched before another one synced still holds the index as it was,
            # and a newer SQLite's check reports that as damage. A search reads it anew, and no
            # write comes between the two in one snapshot.
            try:
                connection.execute(
                    "SELECT rowid FROM passages_fts WHERE passages_fts MATCH 'a' LIMIT 1"
                ).fetchall()
            except sqlite3.DatabaseError as error:
                if not _is_damage(error):
                    raise
            messages = [row[0] for row in connection.execute("PRAGMA integrity_check")]
    except sqlite3.DatabaseError as error:
        if not _is_damage(error):
            raise
        return _table_problems(connection) or [f"{SEARCH_INDEX}: {error}"]
    return [] if messages == ["ok"] else messages


def _table_problems(connection: sqlite3.Connection) -> list[str]:
    """What ``integrity_check`` finds in the tables that are not virtual, each by itself."""
    try:
        names = connection.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table' AND sql NOT LIKE 'CREATE VIRTUAL%'"
        ).fetchall()
        return [
            row[0]
            for name in names
            for row in connection.execute("SELECT * FROM pragma_integrity_check(?)", name)
            if row[0] != "ok"
        ]
    except sqlite3.DatabaseError as error:
        if not _is_damage(error):
            raise
        return [str(error)]


def orphan_rows(connection: sqlite3.Connection) -> int:
    """How many rows point at a row that does not exist (``PRAGMA foreign_key_check``)."""
    return len(connection.execute("PRAGMA foreign_key_check").fetchall())


def only_index_problems(problems: Sequence[str]) -> bool:
    """Whether every one of ``integrity_problems`` is about the search index; true for none.

    A newer SQLite has ``PRAGMA integrity_check`` look into FTS5 tables, and name them.
    """
    return all(SEARCH_INDEX in problem for problem in problems)


def _count_terms(connection: sqlite3.Connection) -> int:
    """Read every segment of the inverted index, through a temporary table of its terms.

    The table is in ``temp``, so nothing is written to the tower.
    """
    with _temporary_tables(connection):
        connection.execute(
            "CREATE VIRTUAL TABLE temp.karazhan_terms USING fts5vocab(main, passages_fts, 'row')"
        )
        try:
            return int(connection.execute("SELECT count(*) FROM temp.karazhan_terms").fetchone()[0])
        finally:
            connection.execute("DROP TABLE temp.karazhan_terms")


# The passages a test query is made from. Which terms a damaged index no longer finds depends on
# where they are in it, so one passage can miss what another meets.
_PROBED = (
    "SELECT p.id, p.text, d.path FROM passages p JOIN documents d ON d.id = p.document_id"
    " ORDER BY length(p.text) DESC, p.id LIMIT 1",
    "SELECT p.id, p.text, d.path FROM passages p JOIN documents d ON d.id = p.document_id"
    " ORDER BY p.id LIMIT 1",
    "SELECT p.id, p.text, d.path FROM passages p JOIN documents d ON d.id = p.document_id"
    " ORDER BY p.id DESC LIMIT 1",
)
# The start of a text for a test query, at most 300 characters: a long line with no space, searched
# whole, takes gigabytes. It ends at the end of the text or before an ASCII character that is no
# letter or digit, always a separator to the tokenizer: a part of a word is no token of the index.
_EXTRACT = re.compile(r"(.{1,300})(?:[\x00-\x2f\x3a-\x40\x5b-\x60\x7b-\x7f]|\Z)", re.DOTALL)
_ASCII_WORD = re.compile(r"[A-Za-z0-9]")


def _phrase_of(text: str, path: str) -> str:
    """An FTS5 query for a passage's own words: the start of its text as one phrase.

    The path is searched for instead when the text has no start that can be cut off whole, or one
    with no ASCII letter or digit, which may hold no token at all; a path always does, as it ends
    in a parser's suffix. Never a term of the index: a term is stemmed, and its stem may be
    another word's.
    """
    match = _EXTRACT.match(text.replace("\x00", " "))  # a NUL ends what FTS5 reads of a query
    column, words = "text", match.group(1) if match else ""
    if not _ASCII_WORD.search(words):
        column, words = "path", path
    quoted = words.replace('"', '""')
    return f'{column} : "{quoted}"'


def _tallies(connection: sqlite3.Connection) -> tuple[int, int, int, int]:
    """How many passages there are, sizes the index holds for them, entries in ``_idx`` (0 or 1)
    and terms, in one snapshot: a sync must not come between.
    """
    with snapshot(connection):
        passages, sizes, entries = connection.execute(
            "SELECT (SELECT count(*) FROM passages), (SELECT count(*) FROM passages_fts_docsize),"
            " (SELECT EXISTS (SELECT 1 FROM passages_fts_idx))"
        ).fetchone()
        return passages, sizes, entries, _count_terms(connection)  # reads every segment


def _finds_its_passages(connection: sqlite3.Connection) -> bool:
    """Whether the index ranks a few passages by their own words."""
    for probe in _PROBED:
        with snapshot(connection):  # the passage and its row in the index as of one moment
            row = connection.execute(probe).fetchone()
            # ``str``: this runs before the integrity check, and a damaged file may hold any type.
            if (
                row
                and not connection.execute(
                    "SELECT bm25(passages_fts) FROM passages_fts"
                    " WHERE passages_fts MATCH ? AND rowid = ? ORDER BY bm25(passages_fts)",
                    (_phrase_of(str(row[1]), str(row[2])), row[0]),
                ).fetchall()
            ):
                return False
    return True


def _look_for_index_problems(connection: sqlite3.Connection) -> list[str]:
    try:
        passages, sizes, entries, terms = _tallies(connection)
        differing = connection.execute(
            "SELECT count(*) FROM passages p JOIN documents d ON d.id = p.document_id"
            " LEFT JOIN passages_fts f ON f.rowid = p.id"
            " WHERE f.rowid IS NULL OR f.text IS NOT p.text"
            "  OR f.heading_path IS NOT p.heading_path"
            "  OR f.title IS NOT d.title OR f.path IS NOT d.path"
        ).fetchone()[0]
        extra = connection.execute(
            "SELECT count(*) FROM passages_fts WHERE rowid NOT IN (SELECT id FROM passages)"
        ).fetchone()[0]
        # With a passage there is a term, and a segment with its entry in ``_idx``: without the
        # entries a word is found only when it lies where a search happens to look first.
        damaged = not (differing or extra) and (
            passages != sizes
            or bool(passages and not (terms and entries))
            or not _finds_its_passages(connection)
        )
    except sqlite3.DatabaseError as error:
        if not _is_damage(error):
            raise
        damaged, differing, extra = True, 0, 0
    problems = [INDEX_DAMAGED] if damaged else []
    if differing:
        one = differing == 1
        problems.append(
            f"{differing} passage{'' if one else 's'} {'is' if one else 'are'} missing from the"
            f" search index or {'differs' if one else 'differ'} from it"
        )
    if extra:
        one = extra == 1
        problems.append(
            f"{extra} row{'' if one else 's'} of the search index"
            f" {'has' if one else 'have'} no passage"
        )
    return problems


def index_problems(connection: sqlite3.Connection) -> list[str]:
    """What is wrong with the search index; empty when nothing is. Reads only.

    ``PRAGMA integrity_check`` does not look into an FTS5 table on an older SQLite (3.37.2), where
    it says ok while every search fails. So the whole index is read, its rows are compared with the
    passages and documents they were made from, and a few passages are searched for by their own
    words. It is evidence, not proof: damage that loses only other words passes.

    What is found is looked for a second time: another process writing can make a read fail in a
    way that only looks like damage.
    """
    return _look_for_index_problems(connection) and _look_for_index_problems(connection)


# Literal statements: the table first, then the shadow tables that outlive a lost or broken one.
_DROP_INDEX = (
    "DROP TABLE IF EXISTS passages_fts",
    "DROP TABLE IF EXISTS passages_fts_data",
    "DROP TABLE IF EXISTS passages_fts_idx",
    "DROP TABLE IF EXISTS passages_fts_content",
    "DROP TABLE IF EXISTS passages_fts_docsize",
    "DROP TABLE IF EXISTS passages_fts_config",
)


def _make_index(connection: sqlite3.Connection) -> int:
    """Drop what there is of the index, create it and fill it; the caller holds a transaction."""
    for statement in _DROP_INDEX:
        connection.execute(statement)
    connection.execute(INDEX_CREATE)
    return connection.execute(INDEX_FILL).rowcount


def _make_index_through_schema(connection: sqlite3.Connection) -> int:
    """``_make_index`` for a table this SQLite cannot drop: its row is deleted from
    ``sqlite_schema`` first, which leaves the shadow tables as ordinary ones. Which damage stops a
    drop depends on the SQLite version: a newer one drops what an older one cannot.

    Committed only when ``quick_check`` then finds nothing. A SQLite in defensive mode refuses to
    write to its schema, and this fails there.
    """
    connection.execute("PRAGMA writable_schema = ON")
    try:
        with _transaction(connection):
            connection.execute(
                "DELETE FROM sqlite_schema WHERE type = 'table' AND name = ?", (SEARCH_INDEX,)
            )
            connection.execute("PRAGMA writable_schema = RESET")
            passages = _make_index(connection)
            found = [row[0] for row in connection.execute("PRAGMA quick_check")]
            if found != ["ok"]:
                raise sqlite3.DatabaseError("; ".join(found[:3]))
            return passages
    finally:
        # Off again, and the schema read anew: after a rollback the connection's would be wrong.
        connection.execute("PRAGMA writable_schema = RESET")


def rebuild_index(connection: sqlite3.Connection, layout: "Layout") -> int:
    """Build the search index again from the passages stored, in one transaction; return how many
    passages it holds. The caller holds the writer.

    The table is dropped and created, which also repairs damaged segments, where deleting its rows
    could not; a table this SQLite cannot drop (which depends on its version) goes by way of the
    schema. A failure changes no table.
    The triggers that keep the index in step are on ``passages`` and ``documents``, so they stay.
    """
    try:
        with _transaction(connection):
            return _make_index(connection)
    except sqlite3.DatabaseError as error:
        if not _is_damage(error):
            raise
        logger.info("the search index cannot be dropped (%s); going by way of the schema", error)
    try:
        return _make_index_through_schema(connection)
    except sqlite3.DatabaseError as error:
        if not _is_damage(error):
            raise
        raise KarazhanError(
            f"cannot reindex the tower {layout.database}: {error}; the index cannot be rebuilt in"
            " this file: create a new tower, add the sources and sync"
        ) from error


def current_journal_mode(connection: sqlite3.Connection) -> str:
    return str(connection.execute("PRAGMA journal_mode").fetchone()[0])


def compile_options(connection: sqlite3.Connection) -> list[str]:
    return [row[0] for row in connection.execute("PRAGMA compile_options")]


@dataclass(frozen=True)
class Hit:
    """A passage a search found, as stored with its document and source.

    ``heading_path`` is the JSON text the passage is stored with, and ``score`` the negated BM25,
    the cosine of a vector search or the fused score of a hybrid one (higher is better).
    ``synced_at`` and ``content_hash`` are the document's, ``revision`` and ``revision_dirty`` the
    source's. ``ordinal`` is the passage's place in its document, counted from 0.
    """

    id: int
    source: str
    path: str
    title: str
    heading_path: str
    start_line: int
    end_line: int
    text: str
    snippet: str
    score: float
    content_hash: str
    synced_at: str
    revision: str | None
    revision_dirty: bool | None
    ordinal: int


@dataclass(frozen=True)
class Filters:
    """What narrows a search: the passage must satisfy all three, and any one of each one's values.

    ``sources`` are source names, ``paths`` are ``fnmatch`` globs on the document's path in its
    source, ``types`` are parser names. An empty one narrows nothing.
    """

    sources: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    types: tuple[str, ...] = ()


# A passage's first words, for a hit with no words of a match to show (a vector search's) or too
# long to look for them.
SNIPPET_WORDS = 24  # as many as FTS5's ``snippet`` is asked for, in tokens
SNIPPET_CHARACTERS = 400  # at most: minified or unspaced text has few words and no end
# FTS5's ``snippet`` takes far more than twice as long for twice the matches in a passage, and runs
# for every match of a search: a longer passage than this is not given to it. With every word a
# match, it took 25 ms at this length and 200 ms at 10,000 characters. Passages are about 2,000
# characters, so one over this is a long code block or text on very few lines.
SNIPPET_PASSAGE_CHARACTERS = 5_000
# The index ranks and cuts first, so the joins for the fields of a hit run on the few passages that
# stay and not on every passage a common word matches. The snippet is made in the same query as the
# rank, where the index's cursor is. It is not free before the LIMIT: SQLite's sorter keeps it for
# every match (measured on 100,000 passages, "the" took 96 ms with it here and 69 ms without). It
# stays here because matching the query again for each top row, to snippet only those, was slower on
# prefixes.
# Characters are counted only for a text of more bytes than ``longest``, which is rare; ``length``
# stops at a NUL, so one with a NUL counts as long.
TOP_SELECT = (
    "SELECT passages_fts.rowid AS id, bm25(passages_fts, ?, ?, ?, ?) AS rank,"
    " CASE WHEN length(CAST(passages_fts.text AS BLOB)) <= {longest}"
    " OR (length(passages_fts.text) <= {longest} AND instr(passages_fts.text, char(0)) = 0)"
    " THEN snippet(passages_fts, 0, '', '', '...', {words}) END AS excerpt"
    " FROM passages_fts{joins}"
    " WHERE passages_fts MATCH ?{where} ORDER BY rank, passages_fts.rowid LIMIT ?"
)
HIT_SELECT = (
    "SELECT p.id, s.name, d.path, d.title, p.heading_path, p.start_line, p.end_line, p.text,"
    " top.excerpt, top.rank, d.content_hash, d.synced_at, s.revision, s.revision_dirty, p.ordinal"
    " FROM ({top}) top JOIN passages p ON p.id = top.id JOIN documents d ON d.id = p.document_id"
    " JOIN sources s ON s.id = d.source_id ORDER BY top.rank, top.id"
)


# The passages a vector search ranked, as the ``top`` of ``HIT_SELECT``; it has no excerpt.
RANKED_SELECT = "SELECT column1 AS id, column2 AS rank, NULL AS excerpt FROM (VALUES {rows})"
HITS_PER_QUERY = 400  # two bound values each, below the 999 an SQLite may allow a statement


def require_sources(connection: sqlite3.Connection, names: Sequence[str]) -> None:
    """Raise ``SourceNotFoundError`` for the first of ``names`` that is not a registered source."""
    for name in names:
        # Not ``_source_rows``: its counts walk every passage of the source.
        found = (
            is_utf8(name)
            and connection.execute("SELECT 1 FROM sources WHERE name = ?", (name,)).fetchone()
        )
        if not found:
            raise _no_such_source(name)


def _filter_joins(filters: Filters) -> str:
    """The joins the clauses of ``filters`` need inside the ranking query, and no more."""
    if not (filters.sources or filters.paths or filters.types):
        return ""
    joins = " JOIN passages p ON p.id = passages_fts.rowid JOIN documents d ON d.id = p.document_id"
    return joins + (" JOIN sources s ON s.id = d.source_id" if filters.sources else "")


def _filter_clauses(filters: Filters) -> tuple[str, list[str | None]]:
    """The ``AND`` clauses of ``filters`` and the values to bind, in the order of the clauses."""
    clauses: list[str] = []
    values: list[str | None] = []
    if filters.sources:
        clauses.append(f"s.name IN ({', '.join('?' * len(filters.sources))})")
        values += filters.sources
    if filters.paths:
        matches = " OR ".join(["karazhan_path_matches(d.path, ?)"] * len(filters.paths))
        clauses.append(f"({matches})")
        # A glob that is not UTF-8 cannot be bound: NULL stands for it, and matches nothing.
        values += [glob if is_utf8(glob) else None for glob in filters.paths]
    if filters.types:
        clauses.append(f"d.parser IN ({', '.join('?' * len(filters.types))})")
        values += filters.types
    return "".join(f" AND {clause}" for clause in clauses), values


def search(
    connection: sqlite3.Connection,
    match: str,
    limit: int,
    weights: Sequence[float],
    filters: Filters,
) -> list[Hit]:
    """The passages an FTS5 ``match`` expression finds within ``filters``, best first.

    ``weights`` are BM25's, one per column of the index in its order; equal scores keep the order
    of the passage ids, so the answer is the same every time. At most ``limit`` come back, and the
    filters apply before that.
    """
    where, values = _filter_clauses(filters)
    top = TOP_SELECT.format(
        joins=_filter_joins(filters),
        where=where,
        longest=SNIPPET_PASSAGE_CHARACTERS,
        words=SNIPPET_WORDS,
    )
    rows = connection.execute(HIT_SELECT.format(top=top), (*weights, match, *values, limit))
    return [_hit(row) for row in rows]


def filtered_passages(connection: sqlite3.Connection, filters: Filters) -> Iterator[int]:
    """The ids of the passages within ``filters``, by the clauses a lexical search uses."""
    where, values = _filter_clauses(filters)
    select = (
        "SELECT p.id FROM passages p JOIN documents d ON d.id = p.document_id"
        " JOIN sources s ON s.id = d.source_id WHERE 1{where}"
    )
    return (row[0] for row in connection.execute(select.format(where=where), values))


def passages_by_id(
    connection: sqlite3.Connection, ranked: Sequence[tuple[int, float]]
) -> list[Hit]:
    """The hits of passages already ranked, each an id and a score, best first and ties by id."""
    hits: list[Hit] = []
    for start in range(0, len(ranked), HITS_PER_QUERY):
        batch = ranked[start : start + HITS_PER_QUERY]
        top = RANKED_SELECT.format(rows=", ".join(["(?, ?)"] * len(batch)))
        # A rank is lower for a better passage, so a score goes in negated.
        values = [value for passage, score in batch for value in (passage, -score)]
        hits += map(_hit, connection.execute(HIT_SELECT.format(top=top), values))
    return hits


def _first_words(text: str) -> str:
    words = text.split()
    shown = " ".join(words[:SNIPPET_WORDS])[:SNIPPET_CHARACTERS]
    return shown + ("..." if len(shown) < len(" ".join(words)) else "")


def _hit(row: Sequence[Any]) -> Hit:
    """A ``Hit`` of a row of ``HIT_SELECT``: its fields in order, with the rank as the score and,
    for a row without an excerpt, the passage's first words as the snippet.
    """
    fields = list(row)
    if fields[8] is None:
        fields[8] = _first_words(fields[7])
    fields[9] = 0.0 - fields[9]  # not -x, which makes a cosine of zero "-0.0"
    fields[13] = None if fields[13] is None else bool(fields[13])
    return Hit(*fields)


def term_passages(connection: sqlite3.Connection, literal: str) -> int:
    """How many passages the index finds for one term's FTS5 literal; the tokenizer decides."""
    row = connection.execute(
        "SELECT count(*) FROM passages_fts WHERE passages_fts MATCH ?", (literal,)
    ).fetchone()
    return int(row[0])


# The answers of ``token_characters`` so far, by tokenizer and character; it starts over when full.
_TOKEN_CHARACTERS: dict[tuple[str, str], bool] = {}
TOKEN_CHARACTERS_LIMIT = 100_000


def token_characters(tokenizer: str, characters: Iterable[str]) -> set[str]:
    """Those of ``characters`` that the FTS5 ``tokenizer`` reads as part of a token.

    SQLite's own tables decide, since they differ from Unicode's (U+19B0 is a letter to Python and
    a separator to unicode61). A character is tried alone: one token means a token character, none
    a separator. A combining mark that SQLite folds away alone (U+0301) is a separator here though
    it joins the word before it, so "e" and U+0301 and "x" count as two words where FTS5 reads one:
    a count that errs high keeps a query within its cap. A character that is a token alone is one
    between letters too (checked over all of Unicode), so a run of them is never split or
    undercounted. The characters not seen before are tried together, in a private in-memory index.
    """
    wanted = set(characters)
    # One ``get`` for each character: another thread may clear the cache between a test and a read.
    known = {c: _TOKEN_CHARACTERS.get((tokenizer, c)) for c in wanted}
    answers = {c: is_token for c, is_token in known.items() if is_token is not None}
    unknown = sorted(wanted - answers.keys())
    if unknown:
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.execute(
                f"CREATE VIRTUAL TABLE probe USING fts5(text, tokenize = '{tokenizer}')"
            )
            connection.execute("CREATE VIRTUAL TABLE tokens USING fts5vocab(probe, 'instance')")
            connection.executemany(
                "INSERT INTO probe (rowid, text) VALUES (?, ?)",
                [(number, c) for number, c in enumerate(unknown, 1)],
            )
            counts = dict(connection.execute("SELECT doc, count(*) FROM tokens GROUP BY doc"))
        if len(_TOKEN_CHARACTERS) + len(unknown) > TOKEN_CHARACTERS_LIMIT:
            _TOKEN_CHARACTERS.clear()
        for number, c in enumerate(unknown, 1):
            answers[c] = _TOKEN_CHARACTERS[tokenizer, c] = counts.get(number) == 1
    return {c for c, is_token in answers.items() if is_token}


def export_to(connection: sqlite3.Connection, destination: Path) -> None:
    """Write a compacted, self-contained copy of the tower; never overwrite a file.

    ``VACUUM INTO`` keeps the application id and the schema version, and writes a rollback-journal
    file that needs no -wal beside it. It accepts an empty file, which is how the copy is private
    from its first byte.
    """
    try:
        _create_private(destination)
    except FileExistsError as error:
        raise KarazhanError(f"{destination} already exists; export does not overwrite") from error
    except OSError as error:
        raise KarazhanError(f"cannot write {destination}: {reason(error)}") from error
    try:
        connection.execute("VACUUM INTO ?", (str(destination),))
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
