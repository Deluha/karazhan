"""tests/conftest.py: what every test runs inside."""

import ast
import os
import subprocess
import sys
from pathlib import Path

from tests._git import commit, git
from tools import verify


def test_no_git_variable_reaches_a_test() -> None:
    assert not [name for name in os.environ if name.startswith("GIT_")]


def test_git_tests_leave_the_callers_repository_alone(tmp_path: Path) -> None:
    """A git hook (pre-push in a linked worktree) exports GIT_DIR to the test run."""
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    git(decoy, "init", "-q", "-b", "main")
    commit(decoy, {"a.txt": "a\n"}, "Decoy")
    before = git(decoy, "for-each-ref")

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--no-cov",
            "-p",
            "no:cacheprovider",
            "tests/test_check_docs_sync.py",
        ],
        cwd=verify.ROOT,
        env={**os.environ, "GIT_DIR": str(decoy / ".git"), "GIT_WORK_TREE": str(decoy)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stdout
    assert git(decoy, "for-each-ref") == before


def test_onnxruntime_is_told_not_to_report_before_the_tests_are_collected() -> None:
    """The offline guard cannot see what native code opens, so the set-up switches it off."""
    code = (
        "import os; from tests import conftest; conftest.pytest_configure(None);"
        " print(os.environ['ORT_DISABLE_TELEMETRY'])"
    )
    environment = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}

    done = subprocess.run(  # noqa: S603 - this interpreter, running the lines above
        [sys.executable, "-c", code],
        cwd=verify.ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )

    assert done.stdout == "1\n"


def test_no_test_decodes_undecodable_bytes_outside_the_helper() -> None:
    """``os.fsdecode(b"\\xff")`` raises on Windows, at import when it sits at module level.

    Write the name as a str with a lone surrogate (``"bad\\udcff"``); ``make_undecodable`` makes it.
    """
    offenders = []
    for path in sorted(Path(__file__).parent.glob("*.py")):
        if path.name == "_towers.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and ast.unparse(node.func) == "os.fsdecode"):
                continue
            for part in ast.walk(node):
                if isinstance(part, ast.Constant) and isinstance(part.value, bytes):
                    try:
                        part.value.decode("utf-8")
                    except UnicodeDecodeError:
                        offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == []
