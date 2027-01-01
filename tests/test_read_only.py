"""The read-only guarantee: no command writes to, moves or deletes anything in a source.

Scope rule "Read-only towards sources". One scenario runs every command of the command line against
a directory source and a git work tree (with a commit, a dirty file, a touched file and an untracked
one), with the tower outside both. Three views of it:

- the source trees are identical afterwards: every path, its bytes, its mode and its mtime, ``.git``
  included, and nothing added or removed;
- the same on trees whose permission bits forbid writing (which proves nothing as root);
- Python's write calls (the ``os``, ``io``, ``shutil``, ``pathlib`` and ``subprocess`` wrappers) are
  patched to refuse a target inside a source, which holds as root and on every platform. A write
  from C code (SQLite) does not pass through them: only the snapshot comparison covers it. A
  refusal is recorded as well as raised, since a per-file step of the engine may swallow the
  exception.

The guard and the snapshot are tested themselves: each kind of write is refused inside a source and
allowed outside, a write injected into the engine is caught, and the snapshot sees a write that
changes only an mtime or a mode, or that git makes to its own index.
"""

import builtins
import contextlib
import functools
import io
import os
import shutil
import stat
import subprocess
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple

import click
import pytest
from click.testing import CliRunner

from karazhan import _sources
from karazhan._benchmarks import BENCHMARKS, benchmark_directory
from karazhan._cli import main
from karazhan._sources import DirectorySource
from tests._git import commit, git, write_files
from tests._models import fake_model, model_files, put_model
from tests._sets import answer, question, write_golden, write_set
from tests.test_cli import COMMANDS, SOURCE_COMMANDS

# The git subcommands a source may be asked, and the one option that keeps ``git status`` from
# refreshing the index (a write to ``.git/index``) when a file's stat data differs from the index's.
READ_ONLY_GIT = frozenset({"rev-parse", "status", "ls-files", "ls-tree", "cat-file", "log", "show"})
NO_LOCKS = "--no-optional-locks"
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
Targets = Callable[[tuple[Any, ...], dict[str, Any]], list[Any]]
Snapshot = dict[str, tuple[Any, ...]]


class SourceWriteError(Exception):
    """A call wrote, moved or deleted something inside a source."""


class World(NamedTuple):
    tower: Path
    notes: Path
    repo: Path
    out: Path


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """Two sources and, apart from both, the tower's folder, a folder for the export, the golden
    questions and a cache that holds a benchmark and a model, so that nothing is downloaded."""
    notes, repo = tmp_path / "sources" / "notes", tmp_path / "sources" / "repo"
    out = tmp_path / "out"
    for folder in (notes / "empty", repo, out):
        folder.mkdir(parents=True)
    write_files(
        notes,
        {
            "a.md": "# Alpha\n\nThe first note.\n",
            "sub/b.md": "# Beta\n\nA second note.\n",
            "sub/c.txt": "plain text\n",
            "data.bin": b"\x00\x01\x02\xff",
            ".gitignore": "ignored.md\n",
            "ignored.md": "# Ignored\n",
        },
    )
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"# Outside\n")
    # A link that leads out of the source; Windows may refuse to make one.
    with contextlib.suppress(OSError, NotImplementedError):
        os.symlink(outside, notes / "link.md")
    git(repo, "init", "-q")
    commit(repo, {"README.md": "# Readme\n", "docs/guide.md": "# Guide\n\nsteps\n"}, "first")
    write_files(repo, {"README.md": "# Readme\n\nedited after the commit\n", "new.md": "# New\n"})
    # Same bytes, other mtime: a plain ``git status`` refreshes the index entry and writes it.
    guide = repo / "docs" / "guide.md"
    times = guide.stat()
    os.utime(guide, ns=(times.st_atime_ns, times.st_mtime_ns + 5_000_000_000))
    write_golden(out / "golden.jsonl", [question("one", "first note", answer("a.md"))])
    monkeypatch.setenv("KARAZHAN_CACHE", str(tmp_path / "cache"))
    write_set(benchmark_directory(BENCHMARKS["scifact"]))
    files = model_files()
    put_model(fake_model(monkeypatch, files), files)  # so that a sync embeds
    return World(tmp_path / "tower", notes, repo, out)


def steps(world: World) -> list[tuple[list[str], int]]:
    """Every command, with the exit code it ends in; one run builds on the one before."""
    return [
        (["init"], 0),
        (["source", "add", str(world.notes), "--name", "notes"], 0),
        (["source", "add", str(world.repo), "--name", "repo"], 0),
        (["source", "list"], 0),
        (["sync", "--dry-run"], 0),
        (["sync"], 0),
        (["sync", "--verbose", "repo"], 0),
        (["sync", "--reembed"], 0),
        (["search", "note"], 0),
        (["read", "notes/a.md"], 0),
        (["serve"], 0),  # with no input, so it ends at once
        (
            ["search", "second note", "--source", "notes", "--path", "sub/*", "--type", "markdown"],
            0,
        ),
        (["eval", "--golden", str(world.out / "golden.jsonl")], 0),
        (["eval", "--set", "scifact"], 0),
        (["eval", "pull", "scifact"], 0),
        (["model", "pull"], 0),
        (["status"], 0),
        (["doctor"], 0),
        (["export", str(world.out / "copy.db")], 0),
        (["migrate"], 0),
        (["reindex"], 0),
        (["purge", "--source", "notes", "--dry-run"], 0),
        (["purge", "--source", "notes"], 1),  # no terminal and no --yes: it refuses to ask
        (["purge", "--path", "*.md", "--source", "notes", "--yes"], 0),
        (["sync"], 0),
        (["purge", "--text", "first note", "--yes"], 0),
        (["sync"], 0),
        (["source", "move", "notes", str(world.notes / "sub")], 0),
        (["sync"], 0),
        (["purge", "--source", "notes", "--yes"], 0),
        (["source", "remove", "repo"], 0),
    ]


def command_paths(group: click.Group, prefix: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    """The name of every command under ``group``, a subcommand as its group's name and its own; a
    group that runs by itself is a command too."""
    found: set[tuple[str, ...]] = set()
    for name, command in group.commands.items():
        if isinstance(command, click.Group):
            found |= command_paths(command, (*prefix, name))
            if command.invoke_without_command:
                found.add((*prefix, name))
        else:
            found.add((*prefix, name))
    return found


def run_every_command(world: World, watch: Sequence[str] = ()) -> None:
    """Run the scenario; ``watch`` is the guard's live list of writes, which must stay empty."""
    for arguments, expected in steps(world):
        # A set brings its own tower and a pull has none.
        towerless = "--set" in arguments or arguments[1:2] == ["pull"]
        tower = [] if towerless else ["--tower", str(world.tower)]
        result = CliRunner().invoke(main, [*arguments, *tower])
        assert not watch, f"{arguments} wrote to a source: {list(watch)}"
        assert result.exit_code == expected, (arguments, result.output, result.exception)


def snapshot(root: Path) -> Snapshot:
    """Every path under ``root`` (links not followed) with its kind, mode, mtime and content."""
    entries: Snapshot = {}
    for folder, names, files in os.walk(root):
        for name in [".", *names, *files]:
            path = os.path.join(folder, name) if name != "." else folder
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                content: bytes | str | None = os.readlink(path)
            elif stat.S_ISREG(info.st_mode):
                content = Path(path).read_bytes()
            else:
                content = None
            key = Path(path).relative_to(root).as_posix()
            entries[key] = (stat.S_IFMT(info.st_mode), info.st_mode, info.st_mtime_ns, content)
    return entries


def changed(before: Snapshot, after: Snapshot) -> list[str]:
    names = before.keys() | after.keys()
    return sorted(name for name in names if before.get(name) != after.get(name))


def test_the_scenario_runs_every_command_of_the_command_line(world: World) -> None:
    ran = {
        tuple(args[: 2 if args[0] == "source" or args[1:2] == ["pull"] else 1])
        for args, _ in steps(world)
    }

    assert ran == command_paths(main)  # a command added without a step here fails this
    known = {(name,) for name in COMMANDS} | {tuple(command) for command in SOURCE_COMMANDS}
    assert known | {("sync",), ("eval", "pull"), ("model", "pull")} == ran


def test_commands_leave_the_sources_as_they_were(world: World) -> None:
    before = snapshot(world.notes), snapshot(world.repo)

    run_every_command(world)

    assert changed(before[0], snapshot(world.notes)) == []
    assert changed(before[1], snapshot(world.repo)) == []


def _set_writable(path: str, writable: bool) -> None:
    mode = os.lstat(path).st_mode
    if stat.S_ISLNK(mode):  # chmod would follow the link
        return
    writes = stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    os.chmod(path, mode | stat.S_IWUSR if writable else mode & ~writes)


def _set_all_writable(roots: Sequence[Path], writable: bool) -> None:
    for root in roots:
        _set_writable(str(root), writable)
        for folder, names, files in os.walk(root):
            for name in [*names, *files]:
                _set_writable(os.path.join(folder, name), writable)


@contextmanager
def read_only(*roots: Path) -> Iterator[None]:
    """Clear every write bit under ``roots``; set the owner's back after, so they can be deleted.

    On Windows ``os.chmod`` only sets or clears the read-only flag of a file, and a folder keeps
    accepting writes: the patched write calls below are the guarantee there, and as root.
    """
    try:
        _set_all_writable(roots, False)
        yield
    finally:
        _set_all_writable(roots, True)


def test_commands_run_against_sources_that_forbid_writing(world: World) -> None:
    with read_only(world.notes, world.repo):
        before = snapshot(world.notes), snapshot(world.repo)

        run_every_command(world)

        assert changed(before[0], snapshot(world.notes)) == []
        assert changed(before[1], snapshot(world.repo)) == []


# The write guard. A call is refused when what it writes resolves inside a source; the tower, the
# export and temporary files stay writable. ``at`` picks the paths from a call's arguments.


def at(*places: tuple[int, str]) -> Targets:
    def pick(args: tuple[Any, ...], kwargs: dict[str, Any]) -> list[Any]:
        return [args[index] if index < len(args) else kwargs.get(name) for index, name in places]

    return pick


def when(file: tuple[int, str], how: tuple[int, str], writes: Callable[[Any], bool]) -> Targets:
    """``file``, but only when the mode or flags in ``how`` ask to write; a default is a read."""

    def pick(args: tuple[Any, ...], kwargs: dict[str, Any]) -> list[Any]:
        value = args[how[0]] if how[0] < len(args) else kwargs.get(how[1])
        return at(file)(args, kwargs) if value is not None and writes(value) else []

    return pick


def _mode_writes(mode: str) -> bool:
    return any(letter in mode for letter in "wax+")


def _flags_write(flags: int) -> bool:
    return bool(flags & WRITE_FLAGS)


_OPEN = when((0, "file"), (1, "mode"), _mode_writes)
_PATH = at((0, "path"))
_BOTH = at((0, "src"), (1, "dst"))
PATCHED: list[tuple[Any, str, Targets]] = [
    (builtins, "open", _OPEN),
    (io, "open", _OPEN),
    (os, "open", when((0, "path"), (1, "flags"), _flags_write)),
    *((os, name, _PATH) for name in ("remove", "unlink", "rmdir", "mkdir", "chmod", "chown")),
    *((os, name, _PATH) for name in ("utime", "truncate", "removedirs", "mkfifo")),
    (os, "makedirs", at((0, "name"))),
    (os, "rename", _BOTH),
    (os, "replace", _BOTH),
    (os, "link", _BOTH),
    (os, "symlink", at((1, "dst"))),
    (shutil, "rmtree", _PATH),
    (shutil, "move", _BOTH),
    *((shutil, name, at((1, "dst"))) for name in ("copyfile", "copy", "copy2", "copytree")),
    (shutil, "copymode", at((1, "dst"))),
    (shutil, "copystat", at((1, "dst"))),
    (Path, "open", when((0, "self"), (1, "mode"), _mode_writes)),
    *((Path, name, at((0, "self"))) for name in ("write_text", "write_bytes", "touch", "mkdir")),
    *((Path, name, at((0, "self"))) for name in ("unlink", "rmdir", "chmod", "lchmod")),
    *((Path, name, at((0, "self"))) for name in ("symlink_to", "hardlink_to")),
    (Path, "rename", at((0, "self"), (1, "target"))),
    (Path, "replace", at((0, "self"), (1, "target"))),
]


def _git_refusal(words: list[str]) -> str | None:
    """Why this command line may not run in a source; None for read-only git without index locks."""
    if Path(words[0]).stem != "git":
        return f"{words[0]} is not git"
    rest, index, locks = words[1:], 0, False
    while index < len(rest) and rest[index].startswith("-"):
        locks = locks or rest[index] == NO_LOCKS
        index += 2 if rest[index] in ("-c", "-C") else 1
    subcommand = rest[index] if index < len(rest) else ""
    if subcommand not in READ_ONLY_GIT:
        return f"git {subcommand} may write"
    return None if locks else f"git {subcommand} without {NO_LOCKS} may refresh the index"


def forbid_writes_into(monkeypatch: pytest.MonkeyPatch, roots: Sequence[Path]) -> list[str]:
    """Patch the write calls so one aimed inside ``roots`` raises; the list gets what was refused.

    Covers ``open`` (``builtins`` and ``io``), ``os``, ``shutil``, the writing ``pathlib`` methods
    and ``subprocess.Popen``, which may start only a read-only git run with ``--no-optional-locks``.
    A subprocess other than git, and an ``os.exec*`` or ``os.spawn*``, is not used by the engine.
    """
    real_roots = [root.resolve() for root in roots]
    refused: list[str] = []

    def inside(path: Any) -> bool:
        if not isinstance(path, str | bytes | os.PathLike):
            return False  # a file descriptor, or no path
        return any(Path(os.path.realpath(os.fsdecode(path))).is_relative_to(r) for r in real_roots)

    def refuse(call: str, what: object) -> None:
        refused.append(f"{call}: {what}")
        raise SourceWriteError(f"{call}: {what}")

    def guard(real: Any, name: str, targets: Targets) -> Callable[..., Any]:
        @functools.wraps(real)
        def guarded(*args: Any, **kwargs: Any) -> Any:
            for path in targets(args, kwargs):
                if path is not None and inside(path):
                    refuse(name, os.fsdecode(path))
            return real(*args, **kwargs)

        return guarded

    for owner, name, targets in PATCHED:
        if not hasattr(owner, name):  # a call this platform or Python does not have
            continue
        monkeypatch.setattr(owner, name, guard(getattr(owner, name), name, targets))

    real_init = subprocess.Popen.__init__

    def popen(self: Any, args: Any, *others: Any, **kwargs: Any) -> None:
        given = [args] if isinstance(args, str | bytes) else list(args)
        words = [os.fsdecode(word) for word in given]
        where = [kwargs.get("cwd"), *(word for word in words if os.path.isabs(word))]
        why = _git_refusal(words)
        if why is not None and any(path is not None and inside(path) for path in where):
            refuse("subprocess", f"{why}: {words}")
        real_init(self, args, *others, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", popen)
    return refused


def test_no_write_call_reaches_a_source(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    refused = forbid_writes_into(monkeypatch, [world.notes, world.repo])

    run_every_command(world, refused)

    assert refused == []


# What each kind of write does to a folder ``d`` that holds ``a.md``, ``sub/x.md`` and ``empty/``.
OPERATIONS: dict[str, Callable[[Path], object]] = {
    "open w": lambda d: open(d / "a.md", "wb").close(),
    "open x": lambda d: open(d / "new.md", "xb").close(),
    "open r+": lambda d: open(d / "a.md", "r+b").close(),
    "io.open a": lambda d: io.open(d / "a.md", "ab").close(),  # noqa: UP020
    "os.open write": lambda d: os.close(os.open(d / "a.md", os.O_WRONLY)),
    "os.open create": lambda d: os.close(os.open(d / "new.md", os.O_CREAT | os.O_WRONLY)),
    "write_bytes": lambda d: (d / "a.md").write_bytes(b"x"),
    "write_text": lambda d: (d / "a.md").write_text("x"),
    "Path.open": lambda d: (d / "a.md").open("wb").close(),
    "touch": lambda d: (d / "new.md").touch(),
    "Path.mkdir": lambda d: (d / "made").mkdir(),
    "Path.unlink": lambda d: (d / "a.md").unlink(),
    "Path.rmdir": lambda d: (d / "empty").rmdir(),
    "Path.rename": lambda d: (d / "a.md").rename(d / "b.md"),
    "Path.replace": lambda d: (d / "a.md").replace(d / "b.md"),
    "Path.chmod": lambda d: (d / "a.md").chmod(0o600),
    "os.replace": lambda d: os.replace(d / "a.md", d / "b.md"),
    "os.rename": lambda d: os.rename(d / "a.md", d / "b.md"),
    "os.remove": lambda d: os.remove(d / "a.md"),
    "os.unlink": lambda d: os.unlink(d / "a.md"),
    "os.mkdir": lambda d: os.mkdir(d / "made"),
    "os.makedirs": lambda d: os.makedirs(d / "x" / "y"),
    "os.rmdir": lambda d: os.rmdir(d / "empty"),
    "shutil.rmtree": lambda d: shutil.rmtree(d / "sub"),
    "os.chmod": lambda d: os.chmod(d / "a.md", 0o600),
    "os.utime": lambda d: os.utime(d / "a.md", ns=(1, 1)),
    "os.truncate": lambda d: os.truncate(d / "a.md", 0),
    "os.link": lambda d: os.link(d / "a.md", d / "b.md"),
    "shutil.move": lambda d: shutil.move(d / "a.md", d / "b.md"),
    "shutil.copyfile": lambda d: shutil.copyfile(d / "a.md", d / "b.md"),
    "move out": lambda d: os.replace(d / "a.md", d.parent / "gone.md"),
    "copy in": lambda d: shutil.copyfile(d.parent / "outside.md", d / "new.md"),
}


@pytest.fixture
def pair(tmp_path: Path) -> tuple[Path, Path]:
    """Two folders with the same files: the one the guard guards, and one it leaves alone."""
    folders = tmp_path / "guarded", tmp_path / "free"
    for folder in folders:
        write_files(folder, {"a.md": "# A\n", "sub/x.md": "# X\n"})
        (folder / "empty").mkdir()
    (tmp_path / "outside.md").write_bytes(b"# Outside\n")
    return folders


@pytest.mark.parametrize("operation", OPERATIONS)
def test_the_guard_refuses_each_write_inside_a_source(
    operation: str, pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    guarded, _ = pair
    before = snapshot(guarded)
    refused = forbid_writes_into(monkeypatch, [guarded])

    with pytest.raises(SourceWriteError):
        OPERATIONS[operation](guarded)

    assert len(refused) == 1
    assert changed(before, snapshot(guarded)) == []


@pytest.mark.parametrize("operation", OPERATIONS)
def test_the_guard_allows_the_same_write_elsewhere(
    operation: str, pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    guarded, free = pair
    refused = forbid_writes_into(monkeypatch, [guarded])

    OPERATIONS[operation](free)

    assert refused == []


def test_the_guard_refuses_a_link_made_inside_a_source(
    pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    guarded, _ = pair
    refused = forbid_writes_into(monkeypatch, [guarded])

    with pytest.raises(SourceWriteError):
        os.symlink(guarded.parent / "outside.md", guarded / "link.md")

    assert len(refused) == 1


def test_the_guard_reads_a_source_freely(
    pair: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    guarded, _ = pair
    refused = forbid_writes_into(monkeypatch, [guarded])

    assert (guarded / "a.md").read_bytes() == b"# A\n"
    with open(guarded / "a.md") as handle:
        assert handle.read() == "# A\n"
    assert os.open(guarded / "a.md", os.O_RDONLY) > 2
    assert sorted(os.listdir(guarded)) == ["a.md", "empty", "sub"]
    assert refused == []


@pytest.mark.parametrize(
    ("command", "allowed"),
    [
        (["git", NO_LOCKS, "-c", "core.quotepath=off", "status", "--porcelain"], True),
        (["git", NO_LOCKS, "ls-files", "--stage", "-z"], True),
        (["git", "status", "--porcelain"], False),  # it may refresh the index
        (["git", NO_LOCKS, "add", "-A"], False),
        (["git", NO_LOCKS, "commit", "-q", "-m", "x", "--allow-empty"], False),
        (["git", "-c", "gc.auto=0", "gc"], False),
        (["python", "-c", "pass"], False),
    ],
)
def test_the_guard_lets_only_read_only_git_run_in_a_source(
    command: list[str], allowed: bool, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = forbid_writes_into(monkeypatch, [world.repo])
    run = functools.partial(
        subprocess.run, command, cwd=world.repo, capture_output=True, check=False
    )

    if allowed:
        run()
        assert refused == []
    else:
        with pytest.raises(SourceWriteError):
            run()
        assert len(refused) == 1


def test_the_guard_sees_a_source_named_by_git_on_the_command_line(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    refused = forbid_writes_into(monkeypatch, [world.repo])

    with pytest.raises(SourceWriteError):
        subprocess.run(["git", "-C", str(world.repo), "status"], check=False)  # noqa: S603, S607

    assert len(refused) == 1


# A write put into the engine, as a mistake of a later change would: the guard must catch it on its
# way through the command line, where the engine may swallow the error of a per-file step.
@pytest.mark.parametrize("operation", ["write_bytes", "os.remove", "os.utime", "os.chmod", "touch"])
@pytest.mark.parametrize("kind", ["directory", "git"])
def test_a_write_injected_into_a_scan_is_caught(
    kind: str, operation: str, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_steps = steps(world)[:3]  # init and both sources
    for arguments, _ in run_steps:
        CliRunner().invoke(main, [*arguments, "--tower", str(world.tower)])
    source: Any = DirectorySource
    folder = world.notes
    if kind == "git":
        source, folder = _sources.GitSource, world.repo
    real_scan = source.scan

    def scan(self: Any, rules: Any) -> Any:
        OPERATIONS[operation](folder)
        return real_scan(self, rules)

    monkeypatch.setattr(source, "scan", scan)
    refused = forbid_writes_into(monkeypatch, [world.notes, world.repo])

    result = CliRunner().invoke(main, ["sync", "--tower", str(world.tower)])

    assert result.exit_code != 0
    assert len(refused) >= 1


def test_a_git_that_may_refresh_the_index_is_caught(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = functools.partial(CliRunner().invoke, main)
    for arguments, _ in steps(world)[:3]:
        run([*arguments, "--tower", str(world.tower)])

    def unlocked(root: Path, *arguments: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(["git", *arguments], cwd=root, capture_output=True, check=False)  # noqa: S603, S607

    monkeypatch.setattr(_sources, "_git", unlocked)
    refused = forbid_writes_into(monkeypatch, [world.repo])

    result = run(["sync", "--tower", str(world.tower)])

    assert result.exit_code != 0
    assert any("without --no-optional-locks" in what for what in refused)


def _rewrite_in_place(root: Path) -> None:
    """New bytes of the same size under the old mtime: only the content differs."""
    path = root / "a.md"
    info = path.stat()
    path.write_bytes(bytes(reversed(path.read_bytes())))
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))


# What a write does to a tree, down to a change of one field: the snapshot must see each of them.
CHANGES: dict[str, Callable[[Path], object]] = {
    "a new file": lambda root: (root / "new.md").write_bytes(b"x"),
    "a removed file": lambda root: (root / "a.md").unlink(),
    "other bytes, same size and mtime": _rewrite_in_place,
    "only the mtime": lambda root: os.utime(root / "a.md", ns=(1, 1)),
    "only the mode": lambda root: (root / "a.md").chmod(0o444),
    "only a folder's mtime": lambda root: os.utime(root / "empty", ns=(1, 1)),
    "a renamed folder": lambda root: (root / "empty").rename(root / "renamed"),
}


@pytest.mark.parametrize("change", CHANGES)
def test_the_snapshot_sees_a_write(change: str, pair: tuple[Path, Path]) -> None:
    folder, _ = pair
    before = snapshot(folder)

    CHANGES[change](folder)

    assert changed(before, snapshot(folder)) != []


def test_the_snapshot_sees_what_git_does_to_its_index(world: World) -> None:
    before = snapshot(world.repo)

    git(world.repo, "status", "--porcelain")  # plain git, as a source is never asked

    assert ".git/index" in changed(before, snapshot(world.repo))
