"""Check the hard rules no lint rule covers: ``python tools/check_conventions.py [path ...]``.

With no path it checks every file git tracks or would track; with paths, only those (the post-edit
hook passes the file it just saw edited). Rules, each named in its message:

- public-module (hard rule 8): a module under ``src/karazhan/`` is private (``_*.py``);
- test-location (hard rule 4): a test file lives under ``tests/``;
- markdown (hard rule 4): markdown is a permanent doc at the root, or guidance under ``.claude/`` or
  ``.github/``.

It grows with the lessons loop: a new rule comes with a test of one violation and one
compliant case.
Prints one line per problem and exits 1 when there is any.
"""

import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent

PACKAGE = PurePosixPath("src/karazhan")
PERMANENT_DOCS = frozenset(
    {
        "AGENTS.md",
        "CLAUDE.md",
        "CODE_OF_CONDUCT.md",
        "CONTRIBUTING.md",
        "README.md",
        "RELEASE_NOTES.md",
        "ROADMAP.md",
        "SECURITY.md",
    }
)
GUIDANCE_DIRS = (".claude", ".github")


def problems_of(path: PurePosixPath) -> list[str]:
    """What the hard rules say is wrong with one file, given by its path from the root."""
    problems = []
    inside = path.relative_to(PACKAGE).parts if path.is_relative_to(PACKAGE) else ()
    # The first part below the package decides: karazhan._store.x is private, karazhan.store is not.
    if path.suffix == ".py" and inside and not inside[0].startswith("_"):
        problems.append(
            f"{path}: public-module: engine modules are private (_*.py) behind the facade"
            " karazhan/__init__.py (hard rule 8)"
        )
    is_test = path.suffix == ".py" and (
        path.name.startswith("test_") or path.stem.endswith("_test") or path.name == "conftest.py"
    )
    if is_test and path.parts[0] != "tests":
        problems.append(f"{path}: test-location: tests live in tests/ only (hard rule 4)")
    if path.suffix.lower() == ".md":
        top_level_doc = len(path.parts) == 1 and path.name in PERMANENT_DOCS
        if not top_level_doc and path.parts[0] not in GUIDANCE_DIRS:
            problems.append(
                f"{path}: markdown: no markdown beyond the permanent docs and the guidance"
                " machinery (hard rule 4)"
            )
    return problems


def check(paths: Iterable[PurePosixPath]) -> list[str]:
    return [problem for path in paths for problem in problems_of(path)]


def repository_files(root: Path) -> list[PurePosixPath]:
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],  # noqa: S607
        cwd=root,
        capture_output=True,
        check=True,
    )
    names = listed.stdout.decode("utf-8").split("\0")
    return [PurePosixPath(name) for name in names if name and (root / name).exists()]


def given_files(arguments: Sequence[str], root: Path) -> list[PurePosixPath]:
    """The given paths that lie inside the repository, from its root."""
    files = []
    for argument in arguments:
        path = Path(argument).resolve()
        if path.is_relative_to(root.resolve()):
            files.append(PurePosixPath(path.relative_to(root.resolve()).as_posix()))
    return files


def main(arguments: Sequence[str] = (), root: Path = ROOT) -> int:
    files = given_files(arguments, root) if arguments else repository_files(root)
    problems = check(files)
    for problem in problems:
        sys.stdout.write(problem + "\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
