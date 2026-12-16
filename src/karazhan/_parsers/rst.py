"""The Curator's reStructuredText parser: sections by adornment, literal blocks and tables whole."""

import re
from typing import ClassVar

from karazhan._parsers._model import (
    Block,
    Headings,
    ParsedDocument,
    block_end,
    block_from_lines,
    indent,
    is_blank,
    paragraph_end,
    stem,
)

_ADORNMENT = re.compile(r"^([!-/:-@\[-`{-~])\1+[ \t]*$")
_EXPLICIT_MARKUP = re.compile(r"^\.\.(?: |$)")
_DIRECTIVE = re.compile(r"^\.\. +(?:\|[^|]+\| +)?[A-Za-z][\w:+.-]*::(?: |$)")
_LIST_ITEM = re.compile(r"^([-*+]|#\.|\d+\.)([ \t]+)\S")
_GRID_BORDER = re.compile(r"^\+-[-+]*\+[ \t]*$")
_SIMPLE_BORDER = re.compile(r"^(=+)(?:[ \t]+=+)+[ \t]*$")


def _adornment(line: str, minimum: int) -> str:
    """The adornment character of ``line`` when it is one at least ``minimum`` long, else ''."""
    match = _ADORNMENT.match(line)
    return match.group(1) if match and len(line.rstrip()) >= minimum else ""


class RstParser:
    name: ClassVar[str] = "rst"
    version: ClassVar[int] = 1
    suffixes: ClassVar[tuple[str, ...]] = (".rst",)
    verbatim: ClassVar[bool] = True

    def parse(self, text: str, path: str) -> ParsedDocument:
        lines = text.split("\n")
        blocks: list[Block] = []
        headings = Headings()
        levels: dict[tuple[str, bool], int] = {}
        first_title = ""

        def section(i: int) -> tuple[int, str, tuple[str, bool]] | None:
            """The last line, title and style of the section title that starts at index ``i``."""
            line = lines[i]
            if _ADORNMENT.match(line):
                if i + 2 < len(lines) and not is_blank(lines[i + 1]):
                    title = lines[i + 1].strip()
                    char = _adornment(line, len(title))
                    under = lines[i + 2]
                    if char and _adornment(under, len(title)) == char:
                        return i + 2, title, (char, True)
                return None
            if indent(line) == 0 and i + 1 < len(lines):
                title = line.strip()
                char = _adornment(lines[i + 1], max(len(title), 2))
                if char:
                    return i + 1, title, (char, False)
            return None

        def starts_item(i: int) -> bool:
            return _LIST_ITEM.match(lines[i]) is not None

        i = 0
        while i < len(lines):
            line = lines[i]
            if is_blank(line):
                i += 1
                continue
            found = section(i)
            if found:
                end, title, style = found
                level = levels.setdefault(style, len(levels) + 1)
                trail = headings.enter(level, title)
                blocks.append(block_from_lines("heading", lines, i, end, trail, level))
                first_title = first_title or title
                i = end + 1
                continue
            if _EXPLICIT_MARKUP.match(line):
                end = block_end(lines, i, 1, lambda _: False)
                if _DIRECTIVE.match(line):
                    blocks.append(block_from_lines("code", lines, i, end, headings.path))
                i = end + 1
                continue
            if _ADORNMENT.match(line):  # a transition, which carries no text
                i += 1
                continue
            if _GRID_BORDER.match(line) or _SIMPLE_BORDER.match(line):
                end = paragraph_end(lines, i, lambda _: False)
                blocks.append(block_from_lines("table", lines, i, end, headings.path))
                i = end + 1
                continue
            item = _LIST_ITEM.match(line)
            if item:
                offset = len(item.group(1)) + len(item.group(2))
                end = block_end(
                    lines, i, offset, lambda k: not starts_item(k) and not is_blank(lines[k])
                )
                blocks.append(block_from_lines("list_item", lines, i, end, headings.path))
                i = end + 1
                continue
            end = paragraph_end(lines, i, lambda _: False)
            blocks.append(block_from_lines("paragraph", lines, i, end, headings.path))
            i = end + 1
            # A paragraph that ends in "::" introduces a literal block: the indented lines after it.
            if lines[end].rstrip().endswith("::"):
                start = end + 1
                while start < len(lines) and is_blank(lines[start]):
                    start += 1
                if start < len(lines) and indent(lines[start]) > indent(line):
                    literal_end = block_end(lines, start, indent(line) + 1, lambda _: False)
                    blocks.append(
                        block_from_lines("code", lines, start, literal_end, headings.path)
                    )
                    i = literal_end + 1
        return ParsedDocument(first_title or stem(path), tuple(blocks))
