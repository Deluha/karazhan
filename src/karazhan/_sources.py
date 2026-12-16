"""The Curator's sources: where documents come from, and the one registry that names them."""

import os
import subprocess
from pathlib import Path
from typing import ClassVar, Protocol

AUTO = "auto"  # not a source: it asks the registry which one fits a folder


class Source(Protocol):
    """A place documents are read from. Register one in ``SOURCES``; nothing else changes."""

    kind: ClassVar[str]
    needs: ClassVar[str]  # what a folder must be for this kind, for the message when it is not

    @classmethod
    def detect(cls, root: Path) -> bool:
        """Whether ``root``, a directory, is this kind of source."""
        ...


class DirectorySource:
    """Every file below a folder."""

    kind: ClassVar[str] = "directory"
    needs: ClassVar[str] = "a directory"

    @classmethod
    def detect(cls, root: Path) -> bool:
        return root.is_dir()


class GitSource:
    """The tracked files of a git work tree that is already cloned on disk."""

    kind: ClassVar[str] = "git"
    needs: ClassVar[str] = "the top level of a git work tree (git must be installed)"

    @classmethod
    def detect(cls, root: Path) -> bool:
        """Whether ``root`` is the top of a work tree; false when git is missing or fails."""
        try:
            found = subprocess.run(
                ["git", "-c", "core.quotepath=off", "rev-parse", "--show-toplevel"],  # noqa: S607
                cwd=root,
                capture_output=True,
                check=False,
            )
        except OSError:  # git is not installed, or cannot run here
            return False
        top = os.fsdecode(found.stdout).rstrip("\n")
        return found.returncode == 0 and Path(top).resolve() == root.resolve()


# Registration order is detection order: git is tried first, the directory is the fallback.
SOURCES: dict[str, type[Source]] = {source.kind: source for source in (GitSource, DirectorySource)}


def detect_kind(root: Path) -> str:
    """The first registered kind whose ``detect`` accepts ``root``."""
    return next(kind for kind, source in SOURCES.items() if source.detect(root))
