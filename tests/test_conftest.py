"""tests/conftest.py: what every test runs inside."""

import os
import subprocess
import sys
from pathlib import Path

from tools import verify

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def git(root: Path, *args: str) -> str:
    completed = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=root,
        env={**os.environ, **GIT_ENV},
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


def test_no_git_variable_reaches_a_test() -> None:
    assert not [name for name in os.environ if name.startswith("GIT_")]


def test_git_tests_leave_the_callers_repository_alone(tmp_path: Path) -> None:
    """A git hook (pre-push in a linked worktree) exports GIT_DIR to the test run."""
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    git(decoy, "init", "-q", "-b", "main")
    (decoy / "a.txt").write_text("a\n")
    git(decoy, "add", "a.txt")
    git(decoy, "commit", "-q", "-m", "Decoy")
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
