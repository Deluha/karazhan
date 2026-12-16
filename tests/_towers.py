"""Towers for the tests: the committed fixtures, and a schema one version ahead of them."""

from pathlib import Path

import pytest

from karazhan import _moroes
from karazhan._moroes import Migration
from karazhan._tower import Layout, create_layout

FIXTURES = Path(__file__).parent / "fixtures" / "towers"
EXTRA_TABLE = Migration(2, "CREATE TABLE extra (x INTEGER) STRICT;\n")


def fresh_tower(root: Path, journal_mode: str = "delete") -> Layout:
    layout = create_layout(root, {})
    _moroes.create_tower(layout, journal_mode)
    return layout


def add_next_migration(monkeypatch: pytest.MonkeyPatch, step: Migration = EXTRA_TABLE) -> None:
    """Make this Karazhan know one schema version more than the towers built so far."""
    steps = [*_moroes.migrations(), step]
    monkeypatch.setattr(_moroes, "migrations", lambda: steps)
