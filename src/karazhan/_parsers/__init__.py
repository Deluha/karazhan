"""The Curator's parsers: the registry that maps a file to its parser, and the decoding of bytes."""

import codecs
from pathlib import PurePosixPath

from karazhan._parsers._model import Block, ParsedDocument, Parser
from karazhan._parsers.html import HtmlParser
from karazhan._parsers.markdown import MarkdownParser
from karazhan._parsers.python import PythonParser
from karazhan._parsers.rst import RstParser
from karazhan._parsers.text import TextParser

__all__ = ["PARSERS", "Block", "ParsedDocument", "Parser", "decode", "parser_for"]

# The one registry: a parser is added here and nowhere else, and its suffixes follow from it.
PARSERS: dict[str, type[Parser]] = {
    parser.name: parser
    for parser in (MarkdownParser, TextParser, RstParser, HtmlParser, PythonParser)
}

_UTF16_BOMS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)


def parser_for(path: str) -> type[Parser] | None:
    """The parser registered for the suffix of ``path`` (case ignored), or None."""
    suffix = PurePosixPath(path).suffix.lower()
    return next((parser for parser in PARSERS.values() if suffix in parser.suffixes), None)


def decode(data: bytes) -> tuple[str, str]:
    """The text of ``data`` and the encoding that read it, with line endings made ``\\n``.

    UTF-8 (a byte-order mark removed) or UTF-16 by its mark; failing both, cp1252 and then latin-1,
    which reads any byte, so the last two are a reported fallback and not a guarantee of meaning.
    """
    candidates = [("utf-8", "utf-8-sig"), ("cp1252", "cp1252")]
    if data.startswith(_UTF16_BOMS):
        candidates.insert(0, ("utf-16", "utf-16"))
    for encoding, codec in candidates:
        try:
            text = data.decode(codec)
        except UnicodeDecodeError:
            continue
        return text.replace("\r\n", "\n").replace("\r", "\n"), encoding
    return data.decode("latin-1").replace("\r\n", "\n").replace("\r", "\n"), "latin-1"
