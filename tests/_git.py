"""Scratch files and git repositories for the tests, isolated from the machine's own git
configuration."""

import os
import shutil
import stat
import subprocess
from collections.abc import Mapping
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
LONG_AGO = 1_000_000_000 * 10**9  # a modification time far from any sync: its stat is trusted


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


def write_files(root: Path, files: Mapping[str, str | bytes]) -> None:
    """Write the files under ``root``, text as UTF-8 with its newlines kept as written.

    ``Path.write_text`` writes each newline as a carriage return and a newline on Windows, which
    changes the sizes and bytes a test compares; the engine reads bytes and never sees the
    platform's newline.
    """
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)


def commit(root: Path, files: dict[str, str], message: str) -> None:
    """Write the files and commit them with the message."""
    write_files(root, files)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)


def settle(root: Path, *names: str) -> None:
    """Make a file look as old as a real one would at its second sync: its stat is then trusted."""
    for name in names:
        os.utime(root / name, ns=(LONG_AGO, LONG_AGO))


def repository(root: Path, name: str, files: dict[str, str]) -> Path:
    """A new git work tree in ``root / name`` with the files committed."""
    path = root / name
    path.mkdir()
    git(path, "init", "-q")
    commit(path, files, "first")
    return path


def remove_git_folder(root: Path) -> None:
    """Delete ``root``'s ``.git`` folder, objects included.

    Git makes its object files read-only, and Windows then refuses to delete them (``WinError 5``)
    until the bit is cleared; ``shutil.rmtree`` alone stops there.
    """
    folder = root / ".git"
    for path in [folder, *folder.rglob("*")]:
        path.chmod(path.stat().st_mode | stat.S_IWRITE)
    shutil.rmtree(folder)
