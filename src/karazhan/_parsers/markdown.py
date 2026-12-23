"""The Curator's Markdown parser: a line-based reading of headings, fences, tables and lists."""

import re
from typing import ClassVar

from karazhan._parsers._model import (
    Block,
    Headings,
    ParsedDocument,
    block_end,
    block_from_lines,
    is_blank,
    stem,
)

_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_ATX_CLOSING = re.compile(r"(?:^|[ \t]+)#+$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_THEMATIC = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
_LIST_ITEM = re.compile(r"^( {0,3})([-*+]|\d{1,9}[.)])(?:([ \t]+)(\S.*)?|$)")
_DELIMITER_ROW = re.compile(r"^ {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$")
_TITLE_KEY = re.compile(r"^title:[ \t]*(.*?)[ \t]*$")


def _front_matter_end(lines: list[str]) -> int:
    """The index of the line that closes a YAML front matter opened on line 1, else -1."""
    if lines and lines[0].rstrip() == "---":
        for i in range(1, len(lines)):
            if lines[i].rstrip() in ("---", "..."):
                return i
    return -1


def _front_matter_title(lines: list[str]) -> str:
    for line in lines:
        match = _TITLE_KEY.match(line)
        if match:
            value = match.group(1)
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            return value
    return ""


class MarkdownParser:
    name: ClassVar[str] = "markdown"
    version: ClassVar[int] = 2
    suffixes: ClassVar[tuple[str, ...]] = (".md", ".markdown")
    verbatim: ClassVar[bool] = True

    def parse(self, text: str, path: str) -> ParsedDocument:
        lines = text.split("\n")
        blocks: list[Block] = []
        headings = Headings()
        title = ""
        first_heading = ""
        first_level_one = ""

        def is_table_start(i: int) -> bool:
            return (
                "|" in lines[i]
                and i + 1 < len(lines)
                and "|" in lines[i + 1]
                and _DELIMITER_ROW.match(lines[i + 1]) is not None
            )

        def starts_list_item(i: int, interrupting: bool) -> bool:
            match = _LIST_ITEM.match(lines[i])
            if not match:
                return False
            if not interrupting:
                return True
            # CommonMark: only a non-empty item, and an ordered one only from 1, cuts a paragraph.
            marker = match.group(2)
            return match.group(4) is not None and (marker[0] in "-*+" or int(marker[:-1]) == 1)

        def starts_block(i: int, interrupting: bool = True) -> bool:
            line = lines[i]
            return bool(
                _ATX.match(line)
                or _FENCE.match(line)
                or _THEMATIC.match(line)
                or is_table_start(i)
                or starts_list_item(i, interrupting)
            )

        def add_heading(first: int, last: int, level: int, heading: str) -> None:
            nonlocal first_heading, first_level_one
            path = headings.enter(level, heading)
            blocks.append(block_from_lines("heading", lines, first, last, path, level))
            first_heading = first_heading or heading
            if level == 1:
                first_level_one = first_level_one or heading

        i = 0
        end_of_front_matter = _front_matter_end(lines)
        if end_of_front_matter > 0:
            front_matter = lines[1:end_of_front_matter]
            title = _front_matter_title(front_matter)
            # Indexed whole, as ordinary text: a description or a tag is worth finding.
            if not all(map(is_blank, front_matter)):
                blocks.append(block_from_lines("paragraph", lines, 0, end_of_front_matter, ()))
            i = end_of_front_matter + 1
        while i < len(lines):
            line = lines[i]
            if is_blank(line) or _THEMATIC.match(line):
                i += 1
                continue
            atx = _ATX.match(line)
            if atx:
                heading = _ATX_CLOSING.sub("", atx.group(2) or "").strip()
                add_heading(i, i, len(atx.group(1)), heading)
                i += 1
                continue
            fence = _FENCE.match(line)
            if fence and not (fence.group(1)[0] == "`" and "`" in fence.group(2)):
                marker = fence.group(1)
                closing = re.compile(rf"^ {{0,3}}{re.escape(marker[0])}{{{len(marker)},}}[ \t]*$")
                end = i + 1
                while end < len(lines) and not closing.match(lines[end]):
                    end += 1
                if end == len(lines):  # unclosed: the fence runs to the end of the file
                    end -= 1
                    while end > i and is_blank(lines[end]):
                        end -= 1
                blocks.append(block_from_lines("code", lines, i, end, headings.path))
                i = end + 1
                continue
            if is_table_start(i):
                end = i + 1
                while (
                    end + 1 < len(lines) and "|" in lines[end + 1] and not is_blank(lines[end + 1])
                ):
                    end += 1
                blocks.append(block_from_lines("table", lines, i, end, headings.path))
                i = end + 1
                continue
            item = _LIST_ITEM.match(line)
            if item:
                spaces = item.group(3) or " "
                offset = (
                    len(item.group(1))
                    + len(item.group(2))
                    + (len(spaces) if len(spaces) <= 4 else 1)
                )
                end = block_end(lines, i, offset, lambda k: not starts_block(k, False))
                blocks.append(block_from_lines("list_item", lines, i, end, headings.path))
                i = end + 1
                continue
            end = i
            underline = None
            while end + 1 < len(lines) and not is_blank(lines[end + 1]):
                if _SETEXT.match(lines[end + 1]):
                    underline = end + 1
                    break
                if starts_block(end + 1):
                    break
                end += 1
            if underline is not None:
                # The line just above the underline is the heading; lines above it stay a paragraph.
                if underline - 1 > i:
                    blocks.append(
                        block_from_lines("paragraph", lines, i, underline - 2, headings.path)
                    )
                level = 1 if lines[underline].lstrip()[0] == "=" else 2
                add_heading(underline - 1, underline, level, lines[underline - 1].strip())
                i = underline + 1
                continue
            blocks.append(block_from_lines("paragraph", lines, i, end, headings.path))
            i = end + 1
        if not title:
            title = first_level_one or first_heading or stem(path)
        return ParsedDocument(title, tuple(blocks))
