"""tools/sqlite_info.py: the SQLite report every CI job prints."""

import sqlite3

import pytest

from tools import sqlite_info


def test_reports_the_version_and_compile_options(capsys: pytest.CaptureFixture[str]) -> None:
    assert sqlite_info.main([]) == 0

    out = capsys.readouterr().out
    assert f"SQLite {sqlite3.sqlite_version}" in out
    assert "THREADSAFE" in out


def test_expect_passes_on_the_running_version() -> None:
    assert sqlite_info.main(["--expect", sqlite3.sqlite_version]) == 0


def test_expect_fails_on_another_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert sqlite_info.main(["--expect", "0.0.0"]) == 1
    assert "expected SQLite 0.0.0" in capsys.readouterr().err
