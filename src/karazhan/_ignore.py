"""The Curator's ignore rules: gitignore syntax and the built-in exclusions, in plain Python."""

import errno
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from karazhan._errors import KarazhanError, reason

GITIGNORE_FILE = ".gitignore"
KARAZHANIGNORE = ".karazhanignore"

# Never indexed, and never re-included by an ignore file (ROADMAP.md, Phase 4 sign-off). They match
# without regard to case, so ``.ENV`` and ``Node_Modules`` are left out on every platform.
BUILTIN_DIRECTORIES = (
    ".git", ".hg", ".svn", ".karazhan", "node_modules", "bower_components", "vendor",
    "__pycache__", ".venv", "venv", ".tox", ".nox", ".mypy_cache", ".pytest_cache",
    ".ruff_cache", "build", "dist", "_build", "target", "site-packages", "*.egg-info",
    ".next", ".nuxt", "htmlcov", ".idea", ".vscode",
)  # fmt: skip
BUILTIN_FILES = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.crt", "*.cer", "*.der", "*.jks",
    "*.keystore", "*.kdbx", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".netrc", ".pgpass",
)  # fmt: skip
VIRTUAL_ENVIRONMENT_MARK = "pyvenv.cfg"  # a directory that holds one is a virtual environment

POSIX_CLASSES = {
    "alpha": "a-zA-Z",
    "digit": "0-9",
    "alnum": "a-zA-Z0-9",
    "upper": "A-Z",
    "lower": "a-z",
    "space": " \\t\\n\\r\\f\\v",
    "blank": " \\t",
    "xdigit": "0-9A-Fa-f",
    "punct": re.escape("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"),
}


def _bracket(segment: str, start: int) -> tuple[str, int] | None:
    """The regular expression of the ``[...]`` class at ``start`` and where it ends, or None."""
    position = start + 1
    negated = segment[position : position + 1] in ("!", "^")
    position += negated
    first, body = position, list[str]()
    while position < len(segment):
        char = segment[position]
        if char == "]" and position > first:
            return "[" + ("^/" if negated else "") + "".join(body) + "]", position + 1
        if char == "\\" and position + 1 < len(segment):
            body.append(re.escape(segment[position + 1]))
            position += 2
        elif char == "[" and segment.startswith("[:", position):
            end = segment.find(":]", position + 2)
            name = segment[position + 2 : end] if end != -1 else ""
            if name not in POSIX_CLASSES:
                return None
            body.append(POSIX_CLASSES[name])
            position = end + 2
        else:
            body.append(char if char == "-" else re.escape(char))
            position += 1
    return None  # no closing bracket: git matches nothing with such a pattern


def _segment(segment: str) -> str | None:
    """The regular expression of one segment of a pattern; None when git would match nothing."""
    out, position = [], 0
    while position < len(segment):
        char = segment[position]
        if char == "\\":
            if position + 1 == len(segment):
                return None
            out.append(re.escape(segment[position + 1]))
            position += 2
        elif char == "[":
            parsed = _bracket(segment, position)
            if parsed is None:
                return None
            out.append(parsed[0])
            position = parsed[1]
        else:
            out.append({"*": "[^/]*", "?": "[^/]"}.get(char) or re.escape(char))
            position += 1
    return "".join(out)


def _trim_trailing_spaces(line: str) -> str:
    """Drop trailing spaces, except one a backslash escapes."""
    end = position = 0
    while position < len(line):
        if line[position] == "\\":
            position += 2
            end = min(position, len(line))
        else:
            position += 1
            if line[position - 1] != " ":
                end = position
    return line[:end]


def _expression(segments: list[str]) -> str | None:
    """The regular expression of a pattern's segments; ``**`` matches any number of directories."""
    if segments == ["**"]:
        return ".*"
    expression, last = "", len(segments) - 1
    for index, segment in enumerate(segments):
        if segment == "**":
            expression += "(?:.*/)?" if index == 0 else "/.+" if index == last else "/(?:.*/)?"
            continue
        translated = _segment(segment)
        if translated is None:
            return None
        after_directories = index > 0 and segments[index - 1] == "**"
        expression += ("" if index == 0 or after_directories else "/") + translated
    return expression


class FolderNotSearchableError(PermissionError):
    """A folder that can be listed but not searched: its ignore files cannot be looked for."""


@dataclass(frozen=True)
class Rule:
    """One pattern of an ignore file, compiled."""

    pattern: re.Pattern[str]
    negated: bool
    directories_only: bool

    @classmethod
    def parse(cls, line: str, *, ignore_case: bool = False) -> "Rule | None":
        """The rule a gitignore line holds; None for a blank line, a comment or no match."""
        line = _trim_trailing_spaces(line)
        if not line or line.startswith("#"):
            return None
        negated = line.startswith("!")
        text = line[negated:]
        directories_only = text.endswith("/")
        text = text.removesuffix("/")
        anchored = "/" in text
        segments: list[str] = []
        for segment in text.removeprefix("/").split("/"):
            if segment != "**" or not segments or segments[-1] != "**":
                segments.append(segment)
        expression = _expression(segments)
        if expression is None:
            return None
        if not anchored:
            expression = "(?:.*/)?" + expression
        try:
            flags = re.DOTALL | (re.IGNORECASE if ignore_case else 0)
            return cls(re.compile(expression, flags), negated, directories_only)
        except re.error:  # a range such as [z-a]
            return None

    def matches(self, path: str, is_directory: bool) -> bool:
        return (is_directory or not self.directories_only) and bool(self.pattern.fullmatch(path))


@dataclass(frozen=True)
class IgnoreFile:
    """The rules of one ignore file, which apply to the paths below its directory."""

    directory: str  # POSIX, relative to the source root; empty at the root
    rules: tuple[Rule, ...]

    @classmethod
    def parse(cls, directory: str, text: str, *, ignore_case: bool = False) -> "IgnoreFile":
        lines = (line.removesuffix("\r") for line in text.removeprefix("﻿").split("\n"))
        rules = (Rule.parse(line, ignore_case=ignore_case) for line in lines)
        return cls(directory, tuple(rule for rule in rules if rule))

    def verdict(self, path: str, is_directory: bool) -> bool | None:
        """True if the last rule that matches excludes the path, False if it re-includes it."""
        inside = path.removeprefix(self.directory + "/") if self.directory else path
        for rule in reversed(self.rules):
            if rule.matches(inside, is_directory):
                return not rule.negated
        return None


def _builtin(patterns: tuple[str, ...], suffix: str = "") -> IgnoreFile:
    text = "\n".join(pattern + suffix for pattern in patterns)
    return IgnoreFile.parse("", text, ignore_case=True)


class TreeMatcher:
    """Decides whether a path of one source is left out, reading each ignore file at most once.

    The rules of each level apply in order: ``.gitignore`` (when asked for), then
    ``.karazhanignore``; a deeper level overrides a shallower one, and the last matching rule
    wins. A file inside an excluded directory is excluded whatever a rule says, as in git, and
    what the built-in exclusions name is excluded for good.
    """

    def __init__(self, root: Path, names: tuple[str, ...]) -> None:
        self._root = root
        self._names = names
        self._directories = _builtin(BUILTIN_DIRECTORIES, "/")
        self._files = _builtin(BUILTIN_FILES)
        self._layers: dict[str, tuple[IgnoreFile, ...]] = {}
        self._excluded: dict[str, bool] = {"": False}

    def _read(self, directory: str, name: str) -> IgnoreFile | None:
        path = self._root / directory / name
        try:
            mode = os.lstat(path).st_mode
        except FileNotFoundError:
            return None
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EPERM):  # no search bit: no ignore file is known
                raise FolderNotSearchableError(error.errno, error.strerror) from error
            raise KarazhanError(f"cannot read the ignore file {path}: {reason(error)}") from error
        if not stat.S_ISREG(mode):  # a link is not followed out of the root
            return None
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return None
        except OSError as error:
            raise KarazhanError(f"cannot read the ignore file {path}: {reason(error)}") from error
        return IgnoreFile.parse(directory, text)

    def _layers_at(self, directory: str) -> tuple[IgnoreFile, ...]:
        """The ignore files that apply below ``directory``, shallowest first."""
        if directory not in self._layers:
            above = self._layers_at(directory.rpartition("/")[0]) if directory else ()
            found = (self._read(directory, name) for name in self._names)
            self._layers[directory] = above + tuple(file for file in found if file)
        return self._layers[directory]

    def read_rules(self, directory: str) -> None:
        """Read the ignore files below ``directory`` now, so ``excludes`` cannot fail on them.

        Raises ``FolderNotSearchableError`` for a folder this user can list but not search.
        """
        self._layers_at(directory)

    def _is_virtual_environment(self, path: str) -> bool:
        try:
            return (self._root / path / VIRTUAL_ENVIRONMENT_MARK).is_file()
        except OSError:  # a folder this user cannot enter: Path.is_file raises on some versions
            return False

    def _decide(self, path: str, is_directory: bool) -> bool:
        directory, _, name = path.rpartition("/")
        if is_directory:
            if self._directories.verdict(name, True):
                return True
            if self._is_virtual_environment(path):
                return True
        elif self._files.verdict(name, False):
            return True
        excluded = False
        for layer in self._layers_at(directory):
            verdict = layer.verdict(path, is_directory)
            if verdict is not None:
                excluded = verdict
        return excluded

    def _excludes_directory(self, path: str) -> bool:
        if path not in self._excluded:
            parent = path.rpartition("/")[0]
            self._excluded[path] = self._excludes_directory(parent) or self._decide(path, True)
        return self._excluded[path]

    def excludes(self, path: str, is_directory: bool) -> bool:
        """Whether the POSIX ``path``, relative to the root, is left out of the source."""
        if self._excludes_directory(path.rpartition("/")[0]):
            return True
        return self._excludes_directory(path) if is_directory else self._decide(path, False)


class IgnoreRules:
    """What a scan leaves out: the built-in exclusions and the ignore files of the tree it reads.

    A directory source honours ``.gitignore`` as well as ``.karazhanignore``; a git source already
    has git's own tracked set, so it asks for ``.karazhanignore`` only.
    """

    def matcher(self, root: Path, *, gitignore: bool) -> TreeMatcher:
        return TreeMatcher(
            root, (GITIGNORE_FILE, KARAZHANIGNORE) if gitignore else (KARAZHANIGNORE,)
        )
