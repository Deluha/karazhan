"""tools/verify.py: every gate runs and one table reports them."""

import sys
from pathlib import Path

import pytest

from tools import verify

PASS = verify.Step("passes", ("-c", "pass"))
FAIL = verify.Step("fails", ("-c", "import sys; print('broken'); sys.exit(3)"))


def test_every_step_passing_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert verify.main([PASS]) == 0

    out = capsys.readouterr().out
    assert "passes  pass" in out
    assert out.endswith("all gates pass\n")


def test_a_failing_step_fails_the_run_and_shows_its_output(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert verify.main([PASS, FAIL]) == 1

    captured = capsys.readouterr()
    assert "fails   FAIL" in captured.out
    assert captured.out.endswith("some gates FAIL\n")
    assert "broken" in captured.err


def test_the_standard_gates_are_lint_format_types_and_tests() -> None:
    assert [step.name for step in verify.STEPS] == ["lint", "format", "types", "tests"]


def test_dev_python_falls_back_to_the_current_interpreter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(verify, "ROOT", tmp_path)

    assert verify.dev_python() == sys.executable
