"""Towers for the tests: the committed fixtures, and a schema one version ahead of them."""

import errno
import os
import shutil
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest

from karazhan import _moroes
from karazhan._errors import reason
from karazhan._moroes import Migration
from karazhan._tower import Layout, create_layout

# Root may search and read what permission bits forbid, so tests of those bits skip for it.
RUNNING_AS_ROOT = getattr(os, "geteuid", lambda: -1)() == 0
FIXTURES = Path(__file__).parent / "fixtures" / "towers"
# The schema the committed towers lead to, and the one a test adds after it: a test that needs an
# older tower or a migration to run says "one ahead" and keeps working as the schema grows.
SCHEMA = _moroes.current_version()
NEXT_SCHEMA = SCHEMA + 1
LATEST_FIXTURE = FIXTURES / f"schema-{SCHEMA:04d}.db"


def refuse_stat(monkeypatch: pytest.MonkeyPatch, name: str, *, lstat: bool = False) -> None:
    """Make ``os.stat`` (``os.lstat`` with ``lstat``) fail with EACCES on a path ending in ``name``.

    ``name`` is a file name, or the last segments of a path ("locked/.gitignore"). A folder this
    user cannot enter makes ``stat`` fail so, for any path through it; the test needs no permission
    bit, so it runs as root and on Windows too.
    """
    function = "lstat" if lstat else "stat"
    real: Callable[..., os.stat_result] = getattr(os, function)

    def refuse(path: Any, *arguments: Any, **keywords: Any) -> os.stat_result:
        if Path(os.fsdecode(path)).as_posix().endswith(f"/{name}"):
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(path, *arguments, **keywords)

    monkeypatch.setattr(os, function, refuse)


def reason_for_missing(path: Path) -> str:
    """The operating system's own words for a folder that is not there, as the engine reports them.

    They differ by system ("No such file or directory" on Linux and macOS, "The system cannot find
    the path specified" on Windows), so a test asks the system rather than spell one out.
    """
    try:
        os.scandir(path).close()
    except OSError as error:
        return reason(error)
    raise AssertionError(f"{path} exists")


def make_undecodable(parent: Path, name: bytes, *, directory: bool = False) -> None:
    """Create a file or folder whose name is not UTF-8; skip where the file system refuses one.

    macOS (APFS) and Windows only take names that decode, so the test cannot run there.
    """
    path = os.fsencode(parent) + os.fsencode(os.sep) + name
    try:
        if directory:
            os.mkdir(path)
        else:
            Path(os.fsdecode(path)).write_bytes(b"# Heading\n\ntext\n")
    except (OSError, UnicodeError):
        pytest.skip("this file system takes no file name that is not valid UTF-8")


def next_migration(name: str, sql: str) -> Migration:
    """A migration that leads to the schema one ahead of the current one."""
    return Migration(NEXT_SCHEMA, f"{NEXT_SCHEMA:04d}_{name}", sql)


# A document row with a given id, source and path; its title and encoding take their defaults.
INSERT_DOCUMENT = (
    "INSERT INTO documents (id, source_id, path, content_hash, size, modified_ns, parser,"
    " parser_version, chunker_version, synced_at)"
    " VALUES (?, ?, ?, 'h', 1, 1, 'markdown', 1, 1, 't')"
)
EXTRA_TABLE = next_migration("extra_table", "CREATE TABLE extra (x INTEGER) STRICT;\n")


def fresh_tower(root: Path, journal_mode: str = "delete") -> Layout:
    layout = create_layout(root, {})
    _moroes.create_tower(layout, journal_mode)
    return layout


def add_next_migration(monkeypatch: pytest.MonkeyPatch, step: Migration = EXTRA_TABLE) -> None:
    """Make this Karazhan know one schema version more than the towers built so far."""
    steps = [*_moroes.migrations(), step]
    monkeypatch.setattr(_moroes, "migrations", lambda: steps)


@contextmanager
def writing(layout: Layout, journal_mode: str = "delete") -> Iterator[_moroes.Connection]:
    """A write session on a connection of its own, behind the store's boundary, as a Tower has."""
    with (
        _moroes.guard(layout, "write"),
        closing(_moroes.open_tower(layout)) as connection,
        _moroes.write_session(layout, connection, journal_mode),
    ):
        yield connection


def damaged_tower(root: Path) -> Layout:
    """The newest committed tower with the first bytes of its passages table's page overwritten."""
    layout = create_layout(root, {})
    shutil.copyfile(LATEST_FIXTURE, layout.database)
    with closing(_moroes.connect(layout.database)) as connection:
        page = connection.execute("SELECT rootpage FROM sqlite_schema WHERE name = 'passages'")
        start = (page.fetchone()[0] - 1) * connection.execute("PRAGMA page_size").fetchone()[0]
    data = bytearray(layout.database.read_bytes())
    data[start : start + 16] = b"\xff" * 16
    layout.database.write_bytes(bytes(data))
    return layout


def old_tower(root: Path, monkeypatch: pytest.MonkeyPatch, journal_mode: str = "delete") -> Layout:
    """The newest committed tower, in a world where the current schema is one ahead of it."""
    layout = create_layout(root, {})
    shutil.copyfile(LATEST_FIXTURE, layout.database)
    if journal_mode == "wal":
        with closing(_moroes.connect(layout.database)) as connection:
            connection.execute("PRAGMA journal_mode = wal")
    add_next_migration(monkeypatch)
    return layout
