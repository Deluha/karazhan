"""The command line's entry point."""

import runpy
import sys

import pytest
from click.testing import CliRunner

from karazhan import __version__
from karazhan._cli import main


def test_version_prints_the_package_version() -> None:
    result = CliRunner().invoke(main, ["--version"])

    assert result.exit_code == 0
    assert result.output == f"karazhan {__version__}\n"


def test_python_dash_m_runs_the_command_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["karazhan", "--version"])

    with pytest.raises(SystemExit) as exit_info:
        runpy.run_module("karazhan", run_name="__main__")

    assert exit_info.value.code == 0
