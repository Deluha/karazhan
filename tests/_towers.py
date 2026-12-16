"""Towers for the tests: the committed fixtures, and a schema one version ahead of them."""

import os
import shutil
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from karazhan import _moroes
from karazhan._moroes import Migration
from karazhan._tower import Layout, create_layout

# Root may search and read what permission bits forbid, so tests of those bits skip for it.
RUNNING_AS_ROOT = getattr(os, "geteuid", lambda: -1)() == 0
FIXTURES = Path(__file__).parent / "fixtures" / "towers"
EXTRA_TABLE = Migration(2, "0002_extra_table", "CREATE TABLE extra (x INTEGER) STRICT;\n")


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


def old_tower(root: Path, monkeypatch: pytest.MonkeyPatch, journal_mode: str = "delete") -> Layout:
    """The committed schema-1 tower, in a world where the current schema is 2."""
    layout = create_layout(root, {})
    shutil.copyfile(FIXTURES / "schema-0001.db", layout.database)
    if journal_mode == "wal":
        with closing(_moroes.connect(layout.database)) as connection:
            connection.execute("PRAGMA journal_mode = wal")
    add_next_migration(monkeypatch)
    return layout
