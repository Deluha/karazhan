"""The Curator's plain-text parser: paragraphs separated by blank lines."""

from typing import ClassVar

from karazhan._parsers._model import (
    Block,
    ParsedDocument,
    block_from_lines,
    is_blank,
    paragraph_end,
    stem,
)


class TextParser:
    name: ClassVar[str] = "text"
    version: ClassVar[int] = 1
    suffixes: ClassVar[tuple[str, ...]] = (".txt", ".text")
    verbatim: ClassVar[bool] = True

    def parse(self, text: str, path: str) -> ParsedDocument:
        lines = text.split("\n")
        blocks: list[Block] = []
        i = 0
        while i < len(lines):
            if is_blank(lines[i]):
                i += 1
                continue
            end = paragraph_end(lines, i, lambda _: False)
            blocks.append(block_from_lines("paragraph", lines, i, end, ()))
            i = end + 1
        return ParsedDocument(stem(path), tuple(blocks))
