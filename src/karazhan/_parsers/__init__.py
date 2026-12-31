"""The Curator's parsers: the registry that maps a file to its parser, and the decoding of bytes."""

import codecs
from collections.abc import Sequence
from pathlib import PurePosixPath

from karazhan._errors import KarazhanError
from karazhan._parsers._model import Block, ParsedDocument, Parser, stem
from karazhan._parsers.html import HtmlParser
from karazhan._parsers.markdown import MarkdownParser
from karazhan._parsers.python import PythonParser
from karazhan._parsers.rst import RstParser
from karazhan._parsers.text import TextParser

__all__ = [
    "FALLBACK_ENCODINGS",
    "PARSERS",
    "Block",
    "ParsedDocument",
    "Parser",
    "decode",
    "looks_binary",
    "parser_for",
    "require_types",
    "stem",
]

# The one registry: a parser is added here and nowhere else, and its suffixes follow from it.
PARSERS: dict[str, type[Parser]] = {
    parser.name: parser
    for parser in (MarkdownParser, TextParser, RstParser, HtmlParser, PythonParser)
}

CP1252, LATIN1 = "cp1252", "latin-1"
FALLBACK_ENCODINGS = frozenset({CP1252, LATIN1})  # what ``decode`` reports when UTF-8 failed
_UTF16_BOMS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)
BINARY_PROBE = 8 * 1024  # a NUL byte within this many bytes of the start marks a file as binary


def parser_for(path: str) -> type[Parser] | None:
    """The parser registered for the suffix of ``path`` (case ignored), or None."""
    suffix = PurePosixPath(path).suffix.lower()
    return next((parser for parser in PARSERS.values() if suffix in parser.suffixes), None)


def require_types(names: Sequence[str]) -> None:
    """Raise unless every one of ``names`` is a parser's name, the file type of a search filter."""
    for name in names:
        if name not in PARSERS:
            raise KarazhanError(f"no file type named {name!r}; the types are {', '.join(PARSERS)}")


def looks_binary(data: bytes) -> bool:
    """Whether ``data`` is a binary file: a NUL byte in its first 8 KiB.

    UTF-16 text is full of NUL bytes, so a byte-order mark says it is text, which ``decode`` reads.
    """
    return b"\0" in data[:BINARY_PROBE] and not data.startswith(_UTF16_BOMS)


def decode(data: bytes) -> tuple[str, str]:
    """The text of ``data`` and the encoding that read it, with line endings made ``\\n``.

    UTF-8 (a byte-order mark removed) or UTF-16 by its mark; failing both, cp1252 and then latin-1,
    which reads any byte, so the last two are a reported fallback and not a guarantee of meaning.
    """
    candidates = [("utf-8", "utf-8-sig"), (CP1252, CP1252)]
    if data.startswith(_UTF16_BOMS):
        candidates.insert(0, ("utf-16", "utf-16"))
    for encoding, codec in candidates:
        try:
            text = data.decode(codec)
        except UnicodeDecodeError:
            continue
        return text.replace("\r\n", "\n").replace("\r", "\n"), encoding
    return data.decode(LATIN1).replace("\r\n", "\n").replace("\r", "\n"), LATIN1
