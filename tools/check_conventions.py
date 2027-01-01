"""Check the hard rules no lint rule covers: ``python tools/check_conventions.py [path ...]``.

With no path it checks every file git tracks or would track; with paths, only those (the post-edit
hook passes the file it just saw edited). Rules, each named in its message:

- public-module (hard rule 8): a module under ``src/karazhan/`` is private (``_*.py``);
- test-location (hard rule 4): a test file lives under ``tests/``;
- markdown (hard rule 4): markdown is a permanent doc at the root, or guidance under ``.claude/`` or
  ``.github/``; the evaluation corpus holds other projects' files, which no rule reads;
- path-separator (a lesson of the store's review): a test does not build expected text with
  ``{value}/`` in an f-string, as a path renders with the platform's separator; it builds the text
  from ``Path``;
- registry (hard rule 1): a module under ``src/karazhan/`` never compares a ``kind``, ``parser``,
  ``embedder`` or ``reranker`` with a literal name a registry holds; it looks the name up in its
  registry;
- engine-output (hard rule 2): a module under ``src/karazhan/`` other than the Opera (``_cli.py``)
  never touches ``sys.stdout`` or ``sys.stderr``.

It grows with the lessons loop: a new rule comes with a test of one violation and one
compliant case.
Prints one line per problem and exits 1 when there is any.
"""

import ast
import subprocess
import sys
from collections.abc import Iterable, Sequence
from contextlib import suppress
from pathlib import Path, PurePosixPath

from karazhan._embedders import EMBEDDERS
from karazhan._parsers import PARSERS
from karazhan._rerankers import RERANKERS
from karazhan._sources import SOURCES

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
        "THIRD_PARTY_NOTICES.md",
    }
)
GUIDANCE_DIRS = (".claude", ".github")
EVALUATION_CORPUS = PurePosixPath("tests/evaluation/corpus")
OPERA = PACKAGE / "_cli.py"
STANDARD_STREAMS = frozenset({"stdout", "stderr", "__stdout__", "__stderr__"})
# Each has a registry (hard rule 1).
REGISTERED_NAMES = frozenset({"kind", "parser", "embedder", "reranker"})
# The names the registries hold; another literal (a parsed block's kind, "table") is not a lookup.
REGISTRY_KEYS = frozenset().union(SOURCES, PARSERS, EMBEDDERS, RERANKERS)


def stream_uses(source: str) -> list[int]:
    """The line of every use of ``sys.stdout`` or ``sys.stderr`` in Python source.

    ``import sys as other`` and ``from sys import stdout`` count; ``os.write(1, ...)`` does not.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []  # ruff and mypy report it; this checker has nothing to add
    sys_names = {"sys"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            sys_names |= {alias.asname or alias.name for alias in node.names if alias.name == "sys"}
    lines = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr in STANDARD_STREAMS
            and isinstance(node.value, ast.Name)
            and node.value.id in sys_names
        ):
            lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and node.module == "sys":
            lines += [node.lineno for alias in node.names if alias.name in STANDARD_STREAMS]
    return sorted(lines)


def _is_registered_name(node: ast.expr) -> bool:
    name = node.id if isinstance(node, ast.Name) else getattr(node, "attr", None)
    return name in REGISTERED_NAMES


def _is_literal_text(node: ast.expr) -> bool:
    """A registered name as a string constant, or a tuple, list or set holding one."""
    if isinstance(node, ast.Constant):
        return node.value in REGISTRY_KEYS
    return isinstance(node, (ast.Tuple, ast.List, ast.Set)) and any(
        _is_literal_text(item) for item in node.elts
    )


def literal_registry_names(source: str) -> list[int]:
    """The line of every comparison of a ``REGISTERED_NAMES`` value with a registry name.

    ``kind == "git"`` and ``parser in ("markdown", "text")`` are chains the registry replaces;
    comparing with a constant defined elsewhere, or looking the name up in the registry, passes.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            if any(map(_is_registered_name, operands)) and any(map(_is_literal_text, operands)):
                lines.append(node.lineno)
    return sorted(lines)


def slash_after_value(source: str) -> list[int]:
    """The line of every f-string that puts ``/`` straight after an interpolated value.

    A constant in capitals (``{SKILL}/``) is not a path; anything else may be, and a path renders
    with a backslash on Windows.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.JoinedStr):
            continue
        for value, after in zip(node.values, node.values[1:], strict=False):
            if (
                isinstance(value, ast.FormattedValue)
                and not (isinstance(value.value, ast.Name) and value.value.id.isupper())
                and isinstance(after, ast.Constant)
                and isinstance(after.value, str)
                and after.value.startswith("/")
            ):
                lines.append(node.lineno)
    return sorted(lines)


def problems_of(path: PurePosixPath, source: str = "") -> list[str]:
    """What the hard rules say is wrong with one file, given by its path from the root.

    ``source`` is the file's text, which the rules that read code need; without it they pass.
    """
    if path.is_relative_to(EVALUATION_CORPUS):
        return []
    problems = []
    inside = path.relative_to(PACKAGE).parts if path.is_relative_to(PACKAGE) else ()
    # The first part below the package decides: karazhan._store.x is private, karazhan.store is not.
    if path.suffix == ".py" and inside and not inside[0].startswith("_"):
        problems.append(
            f"{path}: public-module: engine modules are private (_*.py) behind the facade"
            " karazhan/__init__.py (hard rule 8)"
        )
    if path.suffix == ".py" and path.is_relative_to(PACKAGE) and path != OPERA:
        problems += [
            f"{path}:{line}: engine-output: only the Opera (_cli.py) renders; the engine returns"
            " values or logs, and never uses sys.stdout or sys.stderr (hard rule 2)"
            for line in stream_uses(source)
        ]
    if path.suffix == ".py" and path.is_relative_to(PACKAGE):
        problems += [
            f"{path}:{line}: registry: a kind, parser, embedder or reranker is looked up in its"
            " registry, never compared with a literal name (hard rule 1)"
            for line in literal_registry_names(source)
        ]
    if path.suffix == ".py" and path.parts[0] == "tests":
        problems += [
            f"{path}:{line}: path-separator: an f-string joins a value and '/', which a path"
            " renders as a backslash on Windows; build the expected text from Path"
            for line in slash_after_value(source)
        ]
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


def check(paths: Iterable[PurePosixPath], root: Path = ROOT) -> list[str]:
    problems = []
    for path in paths:
        source = ""
        if path.suffix == ".py" and (path.is_relative_to(PACKAGE) or path.parts[0] == "tests"):
            # A path that is gone or unreadable has no code to check, only a name.
            with suppress(OSError, UnicodeDecodeError):
                source = (root / path).read_text(encoding="utf-8")
        problems += problems_of(path, source)
    return problems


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
    problems = check(files, root)
    for problem in problems:
        sys.stdout.write(problem + "\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
