"""The Curator's parsers: what a parser returns, and the line helpers the line-based ones share."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import ClassVar, Protocol


@dataclass(frozen=True)
class Block:
    """One piece of a document: its kind, 1-based inclusive line range, text and headings."""

    kind: str  # heading, paragraph, code, table, list_item, docstring or comment
    start_line: int
    end_line: int
    text: str
    heading_path: tuple[
        str, ...
    ]  # the headings above the block; a heading's own path includes itself
    level: int  # the heading level of a heading block, 0 for every other kind


@dataclass(frozen=True)
class ParsedDocument:
    """A document's title and its blocks, in document order."""

    title: str
    blocks: tuple[Block, ...]


class Parser(Protocol):
    """Parses one kind of file into a ``ParsedDocument``; ``version`` follows its output.

    ``verbatim`` says that a block's text is its source lines as they are, so a passage can be cut
    from the lines of the file. ``parse`` gets the text and a ``path`` that names the file in a
    warning: the Curator gives the source's name and the POSIX path from its root.
    """

    name: ClassVar[str]
    version: ClassVar[int]
    suffixes: ClassVar[tuple[str, ...]]
    verbatim: ClassVar[bool]

    def parse(self, text: str, path: str) -> ParsedDocument: ...


def stem(path: str) -> str:
    """The file name of ``path`` without its suffix: the title of a document that names none."""
    return PurePosixPath(path).stem


def is_blank(line: str) -> bool:
    return not line.strip()


def indent(line: str) -> int:
    """The width of a line's leading white space, a tab counting to the next multiple of four."""
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip())


def block_end(lines: list[str], start: int, offset: int, lazy: Callable[[int], bool]) -> int:
    """The index of the last line of the indented block that starts at index ``start``.

    A line belongs to it when it is indented by ``offset`` or more, and blank lines belong when an
    indented line follows them. A line indented less continues it only when ``lazy(index)`` says
    so and no blank line comes before it.
    """
    end = start
    i = start + 1
    while i < len(lines):
        if is_blank(lines[i]):
            j = i
            while j < len(lines) and is_blank(lines[j]):
                j += 1
            if j == len(lines) or indent(lines[j]) < offset:
                break
            i = j
        elif indent(lines[i]) >= offset or lazy(i):
            end = i
            i += 1
        else:
            break
    return end


def paragraph_end(lines: list[str], start: int, ends: Callable[[int], bool]) -> int:
    """The index of the last line of the non-blank run from ``start``, cut where ``ends(index)``."""
    end = start
    while end + 1 < len(lines) and not is_blank(lines[end + 1]) and not ends(end + 1):
        end += 1
    return end


class Headings:
    """The stack of headings a block sits under, as a reader of the document would see it."""

    def __init__(self) -> None:
        self._stack: list[tuple[int, str]] = []

    @property
    def path(self) -> tuple[str, ...]:
        return tuple(title for _, title in self._stack)

    def enter(self, level: int, title: str) -> tuple[str, ...]:
        """Close the headings at this level or deeper, open this one and return the new path."""
        while self._stack and self._stack[-1][0] >= level:
            self._stack.pop()
        self._stack.append((level, title))
        return self.path


def block_from_lines(
    kind: str, lines: list[str], first: int, last: int, path: tuple[str, ...], level: int = 0
) -> Block:
    """A block over the 0-based lines ``first`` to ``last``, its text the source lines verbatim."""
    return Block(kind, first + 1, last + 1, "\n".join(lines[first : last + 1]), path, level)
