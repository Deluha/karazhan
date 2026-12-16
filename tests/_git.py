"""Git in a scratch repository for the tests, isolated from the machine's own git configuration."""

import os
import subprocess
from pathlib import Path

ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    # No background maintenance: it writes .git/maintenance.lock after a commit, which races a test
    # that deletes a .git folder (seen on macOS).
    "GIT_CONFIG_COUNT": "2",
    "GIT_CONFIG_KEY_0": "maintenance.auto",
    "GIT_CONFIG_VALUE_0": "false",
    "GIT_CONFIG_KEY_1": "gc.auto",
    "GIT_CONFIG_VALUE_1": "0",
}


def git(root: Path, *args: str) -> str:
    """Run git in ``root`` with no user or system configuration; return its standard output."""
    completed = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=root,
        env={**os.environ, **ENV},
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


def commit(root: Path, files: dict[str, str], message: str) -> None:
    """Write the files and commit them with the message."""
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
