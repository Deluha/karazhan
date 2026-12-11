"""tools/agent_hooks.py: the logic behind the Claude Code hooks."""

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tools import agent_hooks

HOOKS = agent_hooks.ROOT / ".claude" / "hooks"
# The sdist carries tests/ and tools/ but not .claude/.
needs_hooks = pytest.mark.skipif(not HOOKS.is_dir(), reason="no .claude/hooks in this tree")


def write_call(file_path: str, cwd: str = "/") -> dict[str, Any]:
    return {"tool_name": "Write", "cwd": cwd, "tool_input": {"file_path": file_path}}


def run_guard(payload: object, root: Path) -> tuple[int, str]:
    stderr = io.StringIO()
    code = agent_hooks.scribe_write_guard(io.StringIO(json.dumps(payload)), stderr, root)
    return code, stderr.getvalue()


def test_the_scribe_may_write_outside_the_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    assert run_guard(write_call(str(tmp_path / "notes" / "phase-2.md")), repo) == (0, "")


def test_the_scribe_may_not_write_inside_the_repository(tmp_path: Path) -> None:
    code, message = run_guard(write_call(str(tmp_path / "NOTES.md")), tmp_path)

    assert code == agent_hooks.REPORT
    assert "inside the repository" in message


def test_a_relative_path_is_resolved_against_the_session_directory(tmp_path: Path) -> None:
    code, _ = run_guard(write_call("../repo/notes.md", cwd=str(tmp_path / "repo")), tmp_path)

    assert code == agent_hooks.REPORT


def test_a_path_that_climbs_out_of_the_repository_is_allowed(tmp_path: Path) -> None:
    repo = tmp_path / "repo"

    assert run_guard(write_call("../notes.md", cwd=str(repo)), repo)[0] == 0


def test_the_guard_fails_closed(tmp_path: Path) -> None:
    payloads: list[object] = [{"tool_input": {}}, ["not", "an", "object"]]
    for payload in payloads:
        assert run_guard(payload, tmp_path)[0] == agent_hooks.REPORT

    stderr = io.StringIO()
    assert agent_hooks.scribe_write_guard(io.StringIO("{"), stderr, tmp_path) == agent_hooks.REPORT
    assert "unreadable" in stderr.getvalue()


@needs_hooks
def test_the_wrapper_script_runs_the_guard() -> None:
    completed = subprocess.run(  # noqa: S603 - this repository's own script
        [sys.executable, str(HOOKS / "scribe_write_guard.py")],
        input=json.dumps(write_call(str(agent_hooks.ROOT / "NOTES.md"))),
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == agent_hooks.REPORT
    assert "inside the repository" in completed.stderr
