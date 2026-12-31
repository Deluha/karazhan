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


@pytest.mark.parametrize(("notices", "shown"), [(True, True), (False, False)])
def test_a_passing_step_is_quiet_unless_its_notices_are_asked_for(
    notices: bool, shown: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    says = "import sys; print('a table'); print('keep the gain', file=sys.stderr)"
    step = verify.Step("says", ("-c", says), notices=notices)

    assert verify.main([step]) == 0

    captured = capsys.readouterr()
    assert ("keep the gain" in captured.err) == shown
    assert "a table" not in captured.out + captured.err


def test_the_retrieval_step_is_heard_when_it_passes() -> None:
    assert [step.name for step in verify.STEPS if step.notices] == ["retrieval"]


def test_the_standard_gates_are_lint_format_checkers_types_retrieval_and_tests() -> None:
    assert [step.name for step in verify.STEPS] == [
        "lint",
        "format",
        "conventions",
        "guidance",
        "docs-sync",
        "types",
        "types-windows",
        "types-macos",
        "retrieval",
        "tests",
    ]


def test_dev_python_falls_back_to_the_current_interpreter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(verify, "ROOT", tmp_path)

    assert verify.dev_python() == sys.executable


def test_output_that_is_not_valid_in_the_locale_does_not_crash(
    capsys: pytest.CaptureFixture[str],
) -> None:
    emits_bytes = verify.Step(
        "bytes", ("-c", "import sys; sys.stdout.buffer.write(b'\\x81\\xff\\n'); sys.exit(1)")
    )

    assert verify.main([emits_bytes]) == 1
    assert "bytes  FAIL" in capsys.readouterr().out
