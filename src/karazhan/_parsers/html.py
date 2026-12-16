"""The Curator's HTML parser: the main text of a page, with its headings, code, tables and items."""

from collections import Counter
from collections.abc import Mapping
from html.parser import HTMLParser
from typing import ClassVar

from karazhan._parsers._model import Block, Headings, ParsedDocument, stem

# Never text of the page: the title is read on its own, for the document.
_RAW = frozenset({"script", "style", "noscript", "template", "head", "title"})
_DROPPED = _RAW | {"nav", "aside"}
# A page's header and footer are furniture, but those inside the ``main`` or ``article`` that is
# read belong to its content: an article's own header holds its title.
_PAGE_FURNITURE = frozenset({"header", "footer"})
_FURNITURE = _DROPPED | _PAGE_FURNITURE
# The furniture that may be read as content when it is never closed; a script or a template that
# is never closed holds no page, and its text is never prose.
_CHROME = _FURNITURE - _RAW
# The only start tags a head holds; any other one ends it, as in the HTML tree builder.
_HEAD_TAGS = frozenset({"meta", "link", "title", "style", "script", "base"})
# These hold markup of their own inside a head, which does not end it, and neither does a body in
# them, unless no other read of the page has text.
_HEAD_HOLDERS = frozenset({"noscript", "template"})
_HEADINGS = {f"h{level}": level for level in range(1, 7)}
# The tags of these end the text before them, and the next text starts a new paragraph.
_BLOCKS = frozenset(
    {
        "html", "body", "main", "article", "section", "header", "footer", "nav", "aside", "p",
        "div", "blockquote", "dl", "dt", "dd", "figure", "figcaption", "details", "summary",
        "address", "form", "fieldset", "caption",
    }
)  # fmt: skip
# The first of these the page has is read: its one ``main``, else every top-level ``article``.
_ROOTS = ("main", "article", "body")
_BODY = ("body",)
# The reads of a page that has no text yet, each with more kept than the one before.
_STEPS = (
    (_FURNITURE, _BODY),
    (_DROPPED, _ROOTS),
    (_DROPPED, _BODY),
    (_RAW, _ROOTS),
    (_RAW, _BODY),
)


def _collapse(text: str) -> str:
    return " ".join(text.split())


class _Furniture:
    """The element whose content is left out, shared by both passes so they agree on its extent.

    One element at a time: the first furniture tag opened, followed by the depth of its own tag, so
    a stray end tag of another element does not close it and nothing inside it opens another.
    ``kept`` names the page's chrome to read as content from its n-th start tag of that name on
    (counted over every start tag of the name, so the number is the same in both passes and in
    every re-read of the page).
    """

    def __init__(self, kept: Mapping[str, int], *, body_ends_head: bool = False) -> None:
        self.tag: str | None = None
        self.ordinal = 0
        self._depth = 0
        self._holders = 0  # the noscript and template elements open inside a head
        self.held_body = False  # a body start tag was met inside one of them
        self._kept = kept
        self._body_ends_head = body_ends_head
        self._counts: Counter[str] = Counter()

    @property
    def open_chrome(self) -> tuple[str, int] | None:
        """The name and number of the chrome element still open, which is never closed."""
        return (self.tag, self.ordinal) if self.tag in _CHROME else None

    def holds(self, tag: str, *, starting: bool, furniture: bool) -> bool:
        """True when the event lies inside the element, or opens it (``furniture`` says it may)."""
        ordinal = 0
        if self.tag == "head":
            self._in_head(tag, starting=starting)
        if starting and tag in _CHROME:
            ordinal = self._counts[tag]
            self._counts[tag] += 1
            furniture = furniture and ordinal < self._kept.get(tag, ordinal + 1)
        if self.tag is not None:
            if tag == self.tag:
                self._depth += 1 if starting else -1
                if self._depth == 0:
                    self.tag = None
            return True
        if starting and furniture:
            self.tag = tag
            self.ordinal = ordinal
            self._depth = 1
            self._holders = 0
            return True
        return False

    def _in_head(self, tag: str, *, starting: bool) -> None:
        """Follow a head's own markup: a head never closed ends at the first tag not of a head."""
        if tag in _HEAD_HOLDERS:
            self._holders = max(self._holders + (1 if starting else -1), 0)
        elif starting and tag not in _HEAD_TAGS:
            in_holder_body = tag == "body" and self._holders > 0
            self.held_body = self.held_body or in_holder_body
            if not self._holders or (in_holder_body and self._body_ends_head):
                self.tag = None


class _Tags(HTMLParser):
    """A first pass: which tags the document has outside its furniture, to choose what is read."""

    def __init__(
        self, furniture: frozenset[str], kept: Mapping[str, int], *, body_ends_head: bool
    ) -> None:
        super().__init__(convert_charrefs=True)
        self.seen: set[str] = set()
        self._tags = furniture
        self._furniture = _Furniture(kept, body_ends_head=body_ends_head)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self._furniture.holds(tag, starting=True, furniture=tag in self._tags):
            self.seen.add(tag)

    def handle_endtag(self, tag: str) -> None:
        self._furniture.holds(tag, starting=False, furniture=tag in self._tags)


class _Pending:
    """The block being collected: where it starts and ends, and the pieces of its text."""

    def __init__(self, kind: str, level: int, start_line: int | None) -> None:
        self.kind = kind
        self.level = level
        self.start_line = start_line
        self.end_line = start_line or 0
        self.pieces: list[str] = []
        self.rows: list[list[list[str]]] = []  # a table's rows, each a list of cells of pieces

    def text(self) -> str:
        if self.kind == "table":
            rows = (" | ".join(_collapse("".join(cell)) for cell in row) for row in self.rows)
            return "\n".join(row for row in rows if row.strip(" |"))
        joined = "".join(self.pieces)
        return joined.strip("\n").rstrip() if self.kind == "code" else _collapse(joined)


class _Extractor(HTMLParser):
    """The second pass: the blocks inside the root element, outside the dropped ones."""

    def __init__(
        self,
        text: str,
        root: str | None,
        furniture: frozenset[str],
        kept: Mapping[str, int],
        *,
        body_ends_head: bool,
    ) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[Block] = []
        self._line_count = text.count("\n") + 1
        self._root = root
        self._furniture_tags = furniture
        # Inside the root that is read a header and a footer are its own, and kept.
        self._dropped_tags = (
            furniture - _PAGE_FURNITURE if root in ("main", "article") else furniture
        )
        # Before, in or after the root element; each top-level article is a root of its own.
        self._root_state = "before" if root else "in"
        self._root_depth = 0
        self._drop = _Furniture(kept, body_ends_head=body_ends_head)
        self._pre = False
        self._table_depth = 0
        self._list_item = False
        self._block: _Pending | None = None
        self._headings = Headings()
        self._in_title = False
        self._title_done = False
        self._title_pieces: list[str] = []

    @property
    def title(self) -> str:
        return _collapse("".join(self._title_pieces))

    @property
    def open_chrome(self) -> tuple[str, int] | None:
        """The chrome element the page ended inside, once ``finish`` has run."""
        return self._drop.open_chrome

    @property
    def held_body(self) -> bool:
        """True when a ``<body>`` lay inside a head's ``<noscript>`` or ``<template>``."""
        return self._drop.held_body

    def finish(self) -> None:
        self.close()
        self._flush()

    # Blocks

    def _line(self, offset: int = 0) -> int:
        return min(max(self.getpos()[0] + offset, 1), self._line_count)

    def _flush(self) -> None:
        pending, self._block = self._block, None
        if pending is None:
            return
        text = pending.text()
        if not text.strip():
            return
        level = pending.level
        path = self._headings.enter(level, text) if level else self._headings.path
        start = pending.start_line or 1
        self.blocks.append(
            Block(pending.kind, start, max(pending.end_line, start), text, path, level)
        )

    def _open(self, kind: str, level: int = 0, *, at_tag: bool = True) -> _Pending:
        """End the block in hand and start a new one, at this tag's line or at its first text."""
        self._flush()
        self._block = _Pending(kind, level, self._line() if at_tag else None)
        return self._block

    def _add(self, data: str) -> None:
        has_text = bool(data.strip())
        if self._table_depth:
            if has_text and self._block is not None:
                row = self._block.rows[-1]
                if not row:
                    row.append([])
                row[-1].append(data)
                self._mark(self._block, data)
            return
        if self._block is None:
            if not has_text:
                return
            self._block = _Pending("list_item" if self._list_item else "paragraph", 0, None)
        self._block.pieces.append(data)
        if has_text:
            self._mark(self._block, data)

    def _mark(self, pending: _Pending, data: str) -> None:
        """Move the block's line range to cover text that arrived in ``data``."""
        if pending.start_line is None:
            lead = data[: len(data) - len(data.lstrip())]
            pending.start_line = self._line(lead.count("\n"))
        pending.end_line = max(pending.end_line, self._line(data.rstrip().count("\n")))

    def _runs_on(self, tag: str) -> bool:
        """True when the block tag leaves the item or heading in hand open, as a space.

        A list item runs on through every block tag. A heading does so through the kept chrome
        only (a ``<header>`` inside an article's ``<h1>``); a ``<div>`` or a ``<p>`` still ends it.
        """
        heading = self._block is not None and self._block.kind == "heading"
        return self._list_item or (heading and tag in _CHROME)

    # Tables

    def _table_start(self, tag: str) -> None:
        if self._block is None:
            return
        if tag == "table":
            self._table_depth += 1
        elif self._table_depth > 1:  # a nested table's rows and cells run on in the outer cell
            if tag in ("tr", "td", "th") and self._block.rows[-1]:
                self._block.rows[-1][-1].append(" ")
        elif tag == "tr":
            self._block.rows.append([])
        elif tag in ("td", "th"):
            self._block.rows[-1].append([])

    # Events

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title" and not self._title_done:
            self._in_title = True
        # Furniture is told first: an article inside an ``aside`` or a ``nav`` is not a root.
        if self._dropped(tag, starting=True) or self._follow_root(tag, starting=True):
            return
        if self._pre:
            return
        if self._table_depth:
            self._table_start(tag)
        elif tag in _HEADINGS:
            self._list_item = False
            self._open("heading", _HEADINGS[tag])
        elif tag == "pre":
            self._pre = True
            self._open("code")
        elif tag == "table":
            self._open("table").rows.append([])
            self._table_depth = 1
        elif tag in ("ul", "ol"):
            self._list_item = False
            self._flush()
        elif tag == "li":
            self._list_item = True
            self._open("list_item")
        elif tag == "hr":
            self._flush()
        elif tag == "br":
            self._add(" ")
        elif tag in _BLOCKS:
            if self._runs_on(tag):
                self._add(" ")
            else:
                self._open("paragraph", at_tag=tag == "p")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
            self._title_done = True
        if self._dropped(tag, starting=False):
            return
        if self._root_state == "in":
            if self._pre:
                if tag == "pre":
                    self._pre = False
                    self._flush()
            elif self._table_depth:
                if tag == "table":
                    self._table_depth -= 1
                    if self._table_depth == 0:
                        self._flush()
            elif tag in _HEADINGS or tag in ("li", "ul", "ol"):
                self._list_item = False
                self._flush()
            elif tag in _BLOCKS:
                if self._runs_on(tag):
                    self._add(" ")
                else:
                    self._flush()
        self._follow_root(tag, starting=False)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_pieces.append(data)
        if self._drop.tag is None and self._root_state == "in":
            self._add(data)

    # Which part of the document is read

    def _follow_root(self, tag: str, *, starting: bool) -> bool:
        """Track the root element; True when a start tag lies outside it, to be ignored."""
        if tag == self._root:
            if starting:
                if self._root_state == "before":
                    self._root_state = "in"
                    self._root_depth = 0
                    self._headings = Headings()  # a second article does not sit under the first's
                if self._root_state == "in":
                    self._root_depth += 1
            elif self._root_state == "in":
                self._root_depth -= 1
                if self._root_depth == 0:
                    # Every top-level article is read; the only ``main`` is.
                    self._root_state = "before" if tag == "article" else "after"
            return False
        return starting and self._root_state != "in"

    def _dropped(self, tag: str, *, starting: bool) -> bool:
        """True when the event lies inside an element whose content is left out, or opens one."""
        idle = self._drop.tag is None
        # Outside the root a header and a footer are the page's, even when an article's are kept.
        furniture = tag in self._dropped_tags or (
            tag in self._furniture_tags and tag in _PAGE_FURNITURE and self._root_state != "in"
        )
        if not self._drop.holds(tag, starting=starting, furniture=furniture):
            return False
        if idle and not (self._pre or self._table_depth):
            self._flush()
        return True


class HtmlParser:
    name: ClassVar[str] = "html"
    version: ClassVar[int] = 1
    suffixes: ClassVar[tuple[str, ...]] = (".html", ".htm")
    verbatim: ClassVar[bool] = False

    def parse(self, text: str, path: str) -> ParsedDocument:
        # A page is read again until a read has text and the page no longer ends inside chrome it
        # has not kept. It is read a second time, with the body that ends the head, when a read met
        # a ``<body>`` inside a head's holder (``held``): a holder never closed holds the page in
        # it. What stays out is text that is never page text (a script, a style, a title) and a
        # head's unclosed ``<noscript>`` or ``<template>`` with no ``<body>`` after it.
        extractor, held = _read_chain(text, False)
        if held and not extractor.blocks:
            extractor, _ = _read_chain(text, True)
        blocks = tuple(extractor.blocks)
        title = extractor.title or next(
            (b.text for b in blocks if b.kind == "heading" and b.level == 1), stem(path)
        )
        return ParsedDocument(title, blocks)


def _read_chain(text: str, body_ends_head: bool) -> tuple[_Extractor, bool]:
    """Read the page until a read has text and it no longer ends inside chrome it has not kept.

    Returns the last read, and whether any read met a held ``<body>``.
    """
    # A well-formed page never ends inside its chrome. One that does (an ``<aside>`` or a
    # ``<nav>`` never closed) holds the rest of the page in it, so the page is read again with
    # that element, and the ones of its name after it, as content; each read adds one name. A
    # read that has text keeps its root in every re-read after it, so the teasers of a kept
    # element do not replace the page; the reads before it, all empty, let the re-reads choose.
    # The loop keeps re-reading after a read has text, until no chrome is left open.
    kept: dict[str, int] = {}
    root = _root_of(text, _FURNITURE, kept, _ROOTS, body_ends_head=body_ends_head)
    extractor = _read(text, _FURNITURE, kept, root, body_ends_head=body_ends_head)
    held = extractor.held_body
    choose = not extractor.blocks
    while (still_open := extractor.open_chrome) and still_open[0] not in kept:
        kept[still_open[0]] = still_open[1]
        if choose:
            root = _root_of(text, _FURNITURE, kept, _ROOTS, body_ends_head=body_ends_head)
        extractor = _read(text, _FURNITURE, kept, root, body_ends_head=body_ends_head)
        held = held or extractor.held_body
        choose = choose and not extractor.blocks
    # Then each step reads the page again with more kept: the body alone first (an empty
    # ``<main>`` hides the rest), then the header and footer kept, then the menus and asides too,
    # those last two by the root the page has and then by the body.
    for furniture, roots in _STEPS:
        if extractor.blocks:
            break
        root = _root_of(text, furniture, kept, roots, body_ends_head=body_ends_head)
        extractor = _read(text, furniture, kept, root, body_ends_head=body_ends_head)
        held = held or extractor.held_body
    return extractor, held


def _root_of(
    text: str,
    furniture: frozenset[str],
    kept: Mapping[str, int],
    roots: tuple[str, ...],
    *,
    body_ends_head: bool = False,
) -> str | None:
    """The first of ``roots`` the page has outside ``furniture``, if any."""
    tags = _Tags(furniture, kept, body_ends_head=body_ends_head)
    tags.feed(text)
    tags.close()
    return next((tag for tag in roots if tag in tags.seen), None)


def _read(
    text: str,
    furniture: frozenset[str],
    kept: Mapping[str, int],
    root: str | None,
    *,
    body_ends_head: bool = False,
) -> _Extractor:
    """Read the page once without ``furniture``, from ``root`` (all of it when None)."""
    extractor = _Extractor(text, root, furniture, kept, body_ends_head=body_ends_head)
    extractor.feed(text)
    extractor.finish()
    return extractor
