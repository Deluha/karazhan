"""tools/sqlite_info.py: the SQLite report every CI job prints."""

import sqlite3  # noqa: TID251 - compares the version the report prints with the library's own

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


def test_require_passes_on_a_present_option() -> None:
    present = sqlite_info.compile_options()[0]

    assert sqlite_info.main(["--require", present]) == 0


def test_require_fails_on_a_missing_option(capsys: pytest.CaptureFixture[str]) -> None:
    assert sqlite_info.main(["--require", "ENABLE_NOTHING_AT_ALL"]) == 1
    assert "not compiled with ENABLE_NOTHING_AT_ALL" in capsys.readouterr().err
