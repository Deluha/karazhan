"""tools/agent_hooks.py: the logic behind the Claude Code hooks."""

import io
import json
import os
import runpy
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from tools import agent_hooks, verify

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


def edit_call(path: Path) -> dict[str, Any]:
    return {"tool_name": "Edit", "tool_input": {"file_path": str(path)}}


class FakeRunner:
    """Records each command and answers with the given exit code and output."""

    def __init__(self, returncode: int = 0, output: str = "") -> None:
        self.returncode = returncode
        self.output = output
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str], root: Path) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(args))
        return subprocess.CompletedProcess(list(args), self.returncode, self.output, "")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A tree with its own development interpreter, which the post-edit hook must use."""
    scripts = tmp_path / ".venv" / ("Scripts" if sys.platform == "win32" else "bin")
    scripts.mkdir(parents=True)
    (scripts / ("python.exe" if sys.platform == "win32" else "python")).touch()
    return tmp_path


def test_an_edited_python_file_gets_ruff_and_the_convention_checker(repo: Path) -> None:
    runner = FakeRunner()

    assert agent_hooks.post_edit_findings(edit_call(repo / "tools" / "x.py"), repo, runner) == []
    assert {call[0] for call in runner.calls} == {verify.dev_python(repo)} != {sys.executable}
    assert [call[1:3] for call in runner.calls] == [
        ["-m", "ruff"],
        [str(repo / "tools" / "check_conventions.py"), str(repo / "tools" / "x.py")],
    ]


def test_findings_are_reported_to_claude(repo: Path) -> None:
    runner = FakeRunner(1, "x.py:1:1: F401 unused import\n")
    payload = io.StringIO(json.dumps(edit_call(repo / "x.py")))
    stderr = io.StringIO()

    assert agent_hooks.post_edit_check(payload, stderr, repo, runner) == agent_hooks.REPORT
    assert "F401 unused import" in stderr.getvalue()


@pytest.mark.parametrize("name", ["README.md", "../elsewhere/x.py"])
def test_other_files_are_left_alone(repo: Path, name: str) -> None:
    runner = FakeRunner(1)

    assert agent_hooks.post_edit_findings(edit_call(repo / name), repo, runner) == []
    assert runner.calls == []


def test_nothing_runs_without_a_development_environment(tmp_path: Path) -> None:
    runner = FakeRunner(1)

    assert agent_hooks.post_edit_findings(edit_call(tmp_path / "x.py"), tmp_path, runner) == []
    assert runner.calls == []


def test_the_post_edit_hook_never_blocks_on_its_own_error(tmp_path: Path) -> None:
    stderr = io.StringIO()

    assert agent_hooks.post_edit_check(io.StringIO("not json"), stderr, tmp_path) == 0
    assert stderr.getvalue().startswith("post-edit check: the hook failed")


def test_the_real_runner_returns_the_output(tmp_path: Path) -> None:
    completed = agent_hooks.run_quietly([sys.executable, "-c", "print('hi')"], tmp_path)

    assert (completed.returncode, completed.stdout) == (0, "hi\n")


@needs_hooks
@pytest.mark.skipif(
    sys.platform == "win32", reason="the session-start hook runs in Linux cloud sessions"
)
class TestSessionStart:
    """``.claude/hooks/session-start.sh``, run on a scratch tree with a stub set-up script."""

    STUB = (
        "import pathlib\n"
        "pathlib.Path('.venv').mkdir(exist_ok=True)\n"
        "with open('setup.log', 'a') as log:\n"
        "    log.write('ran\\n')\n"
    )

    @pytest.fixture
    def root(self, tmp_path: Path) -> Path:
        (tmp_path / "tools").mkdir()
        (tmp_path / "tools" / "setup_dev_env.py").write_text(self.STUB)
        (tmp_path / "uv.lock").write_text("v1\n")
        return tmp_path

    def start(self, root: Path, remote: bool = True) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_REMOTE"}
        env["CLAUDE_PROJECT_DIR"] = str(root)
        if remote:
            env["CLAUDE_CODE_REMOTE"] = "true"
        return subprocess.run(  # noqa: S603
            ["bash", str(HOOKS / "session-start.sh")],  # noqa: S607
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def runs(self, root: Path) -> int:
        log = root / "setup.log"
        return len(log.read_text().splitlines()) if log.exists() else 0

    def test_it_does_nothing_outside_a_cloud_session(self, root: Path) -> None:
        assert self.start(root, remote=False).returncode == 0
        assert self.runs(root) == 0

    def test_it_sets_up_once_until_the_lockfile_changes(self, root: Path) -> None:
        first = self.start(root)
        self.start(root)

        assert first.stdout == "karazhan: development environment set up in .venv\n"
        assert self.runs(root) == 1
        (root / "uv.lock").write_text("v2\n")
        self.start(root)
        assert self.runs(root) == 2

    def test_a_failed_set_up_is_reported_and_retried(self, root: Path) -> None:
        (root / "tools" / "setup_dev_env.py").write_text("raise SystemExit(1)\n")

        completed = self.start(root)

        assert completed.returncode == 0
        assert "failed" in completed.stdout
        assert not (root / ".venv" / ".karazhan-setup").exists()


@needs_hooks
def test_the_post_edit_wrapper_runs_and_leaves_other_files_alone() -> None:
    completed = subprocess.run(  # noqa: S603 - this repository's own script
        [sys.executable, str(HOOKS / "post_edit_check.py")],
        input=json.dumps(edit_call(agent_hooks.ROOT / "README.md")),
        capture_output=True,
        text=True,
        check=False,
    )

    assert (completed.returncode, completed.stderr) == (0, "")


@needs_hooks
def test_the_scribe_guard_refuses_on_a_python3_older_than_3_10(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "version_info", (3, 9, 6))

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(HOOKS / "scribe_write_guard.py"), run_name="__main__")

    assert stopped.value.code == agent_hooks.REPORT


@needs_hooks
def test_the_scribe_guard_refuses_when_its_logic_cannot_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tools

    monkeypatch.delattr(tools, "agent_hooks")
    monkeypatch.setitem(sys.modules, "tools.agent_hooks", None)

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(HOOKS / "scribe_write_guard.py"), run_name="__main__")

    assert stopped.value.code == agent_hooks.REPORT
