"""The Curator's sources: where documents come from, and the one registry that names them."""

import os
import stat
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Protocol

from karazhan._errors import KarazhanError, is_utf8, printable, reason
from karazhan._ignore import FolderNotSearchableError, IgnoreRules

AUTO = "auto"  # not a source: it asks the registry which one fits a folder
SYMLINK_OUTSIDE = "symlink_outside"
UNREADABLE = "unreadable"
TOO_LARGE = "too_large"
BINARY = "binary"
NOT_A_TOP = "no longer the top of a git work tree"
# What git says in a folder that is in none; ``_git`` runs git in the C locale, so in English.
_NOT_A_REPOSITORY = b"not a git repository"
NOT_UTF8 = "the file name is not valid UTF-8"  # SQLite cannot store such a path
GIT_LINK_MODE = b"120000"  # a tracked symbolic link, in the index
GIT_SUBMODULE_MODE = b"160000"  # a tracked commit of another repository: a directory on disk


@dataclass(frozen=True)
class SourceFile:
    """A file a source offers: its POSIX path from the source root, size and modification time."""

    path: str
    size: int
    modified_ns: int
    root: Path

    def read_bytes(self, limit: int | None = None) -> bytes:
        """The file's bytes, at most ``limit`` of them: a file may have grown since the scan."""
        with (self.root / self.path).open("rb") as handle:
            return handle.read(limit)


@dataclass(frozen=True)
class SkippedFile:
    """A file a source or a sync left out, and why.

    ``reason`` is ``symlink_outside`` or ``unreadable`` from a scan, and ``too_large``,
    ``unreadable`` or ``binary`` from the sync that reads the file; ``detail`` says it in words.
    """

    path: str
    reason: str
    detail: str


@dataclass(frozen=True)
class Scan:
    """What a source offers: its files, sorted by path, and what was left out.

    ``revision`` and ``revision_dirty`` are the commit a git source is at and whether tracked files
    differ from it; both are None for a directory, and for a repository with no commit.
    ``ignored`` counts what the ignore rules removed: files, and for a directory source a whole
    excluded directory counts once, its contents are not walked.
    """

    revision: str | None
    revision_dirty: bool | None
    files: tuple[SourceFile, ...]
    ignored: int
    skipped: tuple[SkippedFile, ...] = ()


def _scan(
    revision: str | None,
    revision_dirty: bool | None,
    files: list[SourceFile],
    ignored: int,
    skipped: list[SkippedFile],
) -> Scan:
    """A ``Scan`` with its files and skipped files in path order, whatever order they were found."""
    return Scan(
        revision,
        revision_dirty,
        tuple(sorted(files, key=lambda file: file.path)),
        ignored,
        tuple(sorted(skipped, key=lambda file: file.path)),
    )


class Source(Protocol):
    """A place documents are read from. Register one in ``SOURCES``; nothing else changes."""

    kind: ClassVar[str]
    needs: ClassVar[str]  # what a folder must be for this kind, for the message when it is not

    def __init__(self, root: Path, settings: Mapping[str, object]) -> None:
        """``root`` is the resolved folder; ``settings`` the JSON stored with it (none read yet)."""

    @classmethod
    def detect(cls, root: Path) -> bool:
        """Whether ``root``, a directory, is this kind of source."""
        ...

    def scan(self, rules: IgnoreRules) -> Scan:
        """The files of the source that survive ``rules``; never reads their contents."""
        ...


def _bad_name(path: str) -> SkippedFile | None:
    """The skip for a path that is not valid UTF-8, shown with its bad characters spelled out."""
    return None if is_utf8(path) else SkippedFile(printable(path), UNREADABLE, NOT_UTF8)


def _file(root: Path, path: str) -> SourceFile | SkippedFile:
    try:
        info = os.stat(root / path)
    except OSError as error:
        return SkippedFile(path, UNREADABLE, reason(error))
    return SourceFile(path, info.st_size, info.st_mtime_ns, root)


def _is_file(entry: os.DirEntry[str]) -> bool:
    """Whether a listed entry is a regular file or a link to one; a broken link is neither.

    Raises ``OSError`` for a link whose target cannot be examined, say one into a folder this user
    cannot enter. ``DirEntry.is_file`` would do the same, but through no call a test can reach.
    """
    if not entry.is_symlink():
        return entry.is_file(follow_symlinks=False)
    try:
        return stat.S_ISREG(os.stat(entry.path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _is_moved(entry: os.DirEntry[str], real_root: Path, path: str) -> bool:
    """Whether a directory entry leads somewhere other than its own place below the root.

    A symbolic link or a Windows junction does; a plain directory below real folders never does.
    """
    return Path(os.path.realpath(entry.path)) != real_root / path


def _is_junction(entry: os.DirEntry[str], real_root: Path, path: str) -> bool:
    """Whether a directory entry is a Windows junction, a directory link that is not a symlink.

    Python 3.12 can tell; 3.11 cannot, so on Windows a directory that leads elsewhere is one.
    Junctions exist nowhere else, and a symbolic link has been refused before this is asked.
    """
    if sys.version_info >= (3, 12):
        return entry.is_junction()
    return os.name == "nt" and _is_moved(entry, real_root, path)


class DirectorySource:
    """Every file below a folder that the ignore rules leave in."""

    kind: ClassVar[str] = "directory"
    needs: ClassVar[str] = "a directory"

    def __init__(self, root: Path, settings: Mapping[str, object]) -> None:
        self._root = root

    @classmethod
    def detect(cls, root: Path) -> bool:
        return root.is_dir()

    def scan(self, rules: IgnoreRules) -> Scan:
        """Walk the folder, honouring ``.gitignore`` and ``.karazhanignore``.

        A directory link, a Windows junction too, is never followed. A file link is followed only
        when its target lies inside the folder and the rules leave the target in; one that points
        out is skipped, as ``symlink_outside``, and one to an excluded target counts as ignored.
        """
        matcher = rules.matcher(self._root, gitignore=True)
        real_root = self._root.resolve()
        files: list[SourceFile] = []
        skipped: list[SkippedFile] = []
        ignored, pending = 0, [""]
        while pending:
            directory = pending.pop()
            try:
                with os.scandir(self._root / directory) as entries:
                    listing = list(entries)
            except OSError as error:
                skipped.append(SkippedFile(directory, UNREADABLE, reason(error)))
                continue
            try:
                matcher.read_rules(directory)
            except FolderNotSearchableError as error:  # listed, but its entries cannot be examined
                skipped.append(SkippedFile(directory, UNREADABLE, reason(error)))
                continue
            for entry in listing:
                path = f"{directory}/{entry.name}" if directory else entry.name
                if entry.is_dir(follow_symlinks=False):
                    if _is_junction(entry, real_root, path):
                        continue  # as a directory link: not followed, and nothing to report
                    if matcher.excludes(path, True):
                        ignored += 1
                    elif bad := _bad_name(path):
                        skipped.append(bad)  # once: nothing below it is walked
                    else:
                        pending.append(path)
                else:
                    try:
                        regular = _is_file(entry)
                    except OSError as error:
                        skipped.append(SkippedFile(path, UNREADABLE, reason(error)))
                        continue
                    if not regular:
                        continue
                    if matcher.excludes(path, False):
                        ignored += 1
                        continue
                    if bad := _bad_name(path):
                        skipped.append(bad)
                        continue
                    target = Path(entry.path).resolve()
                    if entry.is_symlink():
                        if not target.is_relative_to(real_root):
                            skipped.append(
                                SkippedFile(path, SYMLINK_OUTSIDE, f"points to {target}")
                            )
                            continue
                        # A link must not lead to what the rules leave out: ``.env``, a dependency.
                        if matcher.excludes(target.relative_to(real_root).as_posix(), False):
                            ignored += 1
                            continue
                    found = _file(self._root, path)
                    if isinstance(found, SourceFile):
                        files.append(found)
                    else:
                        skipped.append(found)
        return _scan(None, None, files, ignored, skipped)


def _git(root: Path, *arguments: str) -> subprocess.CompletedProcess[bytes]:
    """Run git in ``root`` with a fixed argument list and no shell.

    ``--no-optional-locks`` keeps ``git status`` from refreshing the index: a source is only read.
    ``LC_ALL=C`` keeps git's messages in English, which ``_toplevel`` matches (gettext ignores
    ``LANGUAGE`` in the C locale); it changes no path, as git does not re-encode them.
    """
    return subprocess.run(  # noqa: S603
        ["git", "--no-optional-locks", "-c", "core.quotepath=off", *arguments],  # noqa: S607
        cwd=root,
        env={**os.environ, "LC_ALL": "C"},
        capture_output=True,
        check=False,
    )


def _run_git(root: Path, *arguments: str) -> subprocess.CompletedProcess[bytes]:
    """``_git``, with git itself missing or unable to run as the error that names the remedy."""
    try:
        return _git(root, *arguments)
    except OSError as error:
        raise KarazhanError(
            f"cannot run git for the source {root}: {reason(error)};"
            " install git, or remove the source and add it with --kind directory"
        ) from error


def _failed(root: Path, done: subprocess.CompletedProcess[bytes]) -> KarazhanError:
    lines = [line.strip() for line in os.fsdecode(done.stderr).splitlines() if line.strip()]
    return KarazhanError(f"git failed in the source {root}: {lines[-1] if lines else 'no message'}")


def _git_output(root: Path, *arguments: str, allow_failure: bool = False) -> bytes | None:
    """Standard output of a git command; None for a failure the caller accepts, else an error."""
    done = _run_git(root, *arguments)
    if done.returncode == 0:
        return done.stdout
    if allow_failure:
        return None
    raise _failed(root, done)


def _toplevel(root: Path) -> bytes | None:
    """What ``git rev-parse --show-toplevel`` prints in ``root``; None when it is in no repository.

    Any other failure, say git's refusal of a folder that another user owns, is an error that
    carries git's own words, which name the remedy.
    """
    done = _run_git(root, "rev-parse", "--show-toplevel")
    if done.returncode == 0:
        return done.stdout
    if _NOT_A_REPOSITORY in done.stderr:
        return None
    raise _failed(root, done)


def _tracked_file(
    root: Path, real_root: Path, path: str, inside: dict[str, bool]
) -> SourceFile | SkippedFile | None:
    """A tracked file read from the working tree; None when no regular file is there now."""
    directory = path.rpartition("/")[0]
    if directory not in inside:  # one check per directory: a link may lead out through it
        inside[directory] = (root / directory).resolve().is_relative_to(real_root)
    if not inside[directory]:
        return SkippedFile(path, SYMLINK_OUTSIDE, f"{directory} leads outside the source")
    try:
        mode = os.lstat(root / path).st_mode
    except (FileNotFoundError, NotADirectoryError):  # deleted from the working tree
        return None
    except OSError as error:
        return SkippedFile(path, UNREADABLE, reason(error))
    return _file(root, path) if stat.S_ISREG(mode) else None


def _is_top(toplevel: bytes, root: Path) -> bool:
    """Whether the output of ``git rev-parse --show-toplevel`` names ``root`` itself."""
    return Path(os.fsdecode(toplevel).rstrip("\n")).resolve() == root.resolve()


class GitSource:
    """The tracked files of a git work tree that is already cloned on disk."""

    kind: ClassVar[str] = "git"
    needs: ClassVar[str] = "the top level of a git work tree (git must be installed)"

    def __init__(self, root: Path, settings: Mapping[str, object]) -> None:
        self._root = root

    @classmethod
    def detect(cls, root: Path) -> bool:
        """Whether ``root`` is the top of a work tree; false when git is missing or fails."""
        try:
            found = _git(root, "rev-parse", "--show-toplevel")
        except OSError:  # git is not installed, or cannot run here
            return False
        return found.returncode == 0 and _is_top(found.stdout, root)

    def scan(self, rules: IgnoreRules) -> Scan:
        """List what git tracks, read from the working tree, at the checked-out commit.

        ``.karazhanignore`` and the built-in exclusions apply; ``.gitignore`` does not, since git's
        own list is the tracked set. A tracked link counts as ignored. A tracked file that is not a
        regular file in the working tree now is left out, and one that is reached through a link
        out of the work tree is skipped, as ``symlink_outside``. A folder that cannot be opened is
        skipped whole, as a directory source does, and so is one that is no longer the top of a
        work tree: git would read an enclosing repository.
        """
        root = self._root
        try:
            os.scandir(root).close()  # git cannot start in a folder that is gone, or cannot be read
        except OSError as error:
            return _scan(None, None, [], 0, [SkippedFile("", UNREADABLE, reason(error))])
        toplevel = _toplevel(root)
        if toplevel is None or not _is_top(toplevel, root):
            # Git would read an enclosing repository, or none: nothing here is known, so nothing is
            # removed and no commit is stamped. Any other failure of git is an error, not this.
            return _scan(None, None, [], 0, [SkippedFile("", UNREADABLE, NOT_A_TOP)])
        head = _git_output(root, "rev-parse", "--verify", "--quiet", "HEAD", allow_failure=True)
        revision = head.decode("ascii").strip() if head else None
        dirty = None
        if revision is not None:
            dirty = bool(_git_output(root, "status", "--porcelain", "--untracked-files=no"))
        listing = _git_output(root, "ls-files", "--stage", "-z") or b""
        entries = {}  # a path in conflict is listed once per stage
        for entry in filter(None, listing.split(b"\0")):
            meta, _, name = entry.partition(b"\t")
            entries[os.fsdecode(name)] = meta.split(b" ", 1)[0]
        matcher, real_root = rules.matcher(root, gitignore=False), root.resolve()
        files: list[SourceFile] = []
        skipped: list[SkippedFile] = []
        ignored = 0
        inside: dict[str, bool] = {}
        for path, mode in entries.items():
            if mode == GIT_SUBMODULE_MODE:
                continue
            try:
                if mode == GIT_LINK_MODE or matcher.excludes(path, False):
                    ignored += 1
                    continue
            except FolderNotSearchableError as error:  # as for the tracked file itself below
                skipped.append(SkippedFile(path, UNREADABLE, reason(error)))
                continue
            if bad := _bad_name(path):
                skipped.append(bad)
                continue
            found = _tracked_file(root, real_root, path, inside)
            if isinstance(found, SourceFile):
                files.append(found)
            elif found is not None:
                skipped.append(found)
        return _scan(revision, dirty, files, ignored, skipped)


# Registration order is detection order: git is tried first, the directory is the fallback.
SOURCES: dict[str, type[Source]] = {source.kind: source for source in (GitSource, DirectorySource)}


def detect_kind(root: Path) -> str:
    """The first registered kind whose ``detect`` accepts ``root``."""
    return next(kind for kind, source in SOURCES.items() if source.detect(root))
