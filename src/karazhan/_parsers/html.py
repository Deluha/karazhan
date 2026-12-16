"""The Curator's HTML parser: the main text of a page, with its headings, code, tables and items."""

from html.parser import HTMLParser
from typing import ClassVar

from karazhan._parsers._model import Block, Headings, ParsedDocument, stem

# The head and the title go with the page furniture: the title is read on its own, for the document.
_DROPPED = frozenset({"script", "style", "nav", "aside", "noscript", "template", "head", "title"})
# A page's header and footer are furniture, but those inside the ``main`` or ``article`` that is
# read belong to its content: an article's own header holds its title.
_PAGE_FURNITURE = frozenset({"header", "footer"})
_FURNITURE = _DROPPED | _PAGE_FURNITURE
_HEADINGS = {f"h{level}": level for level in range(1, 7)}
# The tags of these end the text before them, and the next text starts a new paragraph.
_BLOCKS = frozenset(
    {
        "html", "body", "main", "article", "section", "p", "div", "blockquote", "dl", "dt", "dd",
        "figure", "figcaption", "details", "summary", "address", "form", "fieldset", "caption",
    }
)  # fmt: skip
# The first of these the page has is read: its one ``main``, else every top-level ``article``.
_ROOTS = ("main", "article", "body")


def _collapse(text: str) -> str:
    return " ".join(text.split())


class _Tags(HTMLParser):
    """A first pass: which tags the document has outside its furniture, to choose what is read."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.seen: set[str] = set()
        self._furniture = 0  # the open elements whose content is left out

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "body":
            self._furniture = 0  # a head that is never closed ends where the body starts
        if not self._furniture:
            self.seen.add(tag)
        if tag in _FURNITURE:
            self._furniture += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in _FURNITURE:
            self._furniture = max(0, self._furniture - 1)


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

    def __init__(self, text: str, root: str | None) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[Block] = []
        self._line_count = text.count("\n") + 1
        self._root = root
        self._dropped_tags = _DROPPED if root in ("main", "article") else _DROPPED | _PAGE_FURNITURE
        # Before, in or after the root element; each top-level article is a root of its own.
        self._root_state = "before" if root else "in"
        self._root_depth = 0
        self._drop: str | None = None
        self._drop_depth = 0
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
            if self._list_item:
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
                if self._list_item:
                    self._add(" ")
                else:
                    self._flush()
        self._follow_root(tag, starting=False)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_pieces.append(data)
        if self._drop is None and self._root_state == "in":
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
        if self._drop == "head" and starting and tag == "body":
            self._drop = None  # a head that is never closed ends where the body starts
        if self._drop is not None:
            if tag == self._drop:
                self._drop_depth += 1 if starting else -1
                if self._drop_depth == 0:
                    self._drop = None
            return True
        # Outside the root a header and a footer are the page's, even when an article's are kept.
        furniture = tag in self._dropped_tags or (
            tag in _PAGE_FURNITURE and self._root_state != "in"
        )
        if starting and furniture:
            if not (self._pre or self._table_depth):
                self._flush()
            self._drop = tag
            self._drop_depth = 1
            return True
        return False


class HtmlParser:
    name: ClassVar[str] = "html"
    version: ClassVar[int] = 1
    suffixes: ClassVar[tuple[str, ...]] = (".html", ".htm")
    verbatim: ClassVar[bool] = False

    def parse(self, text: str, path: str) -> ParsedDocument:
        tags = _Tags()
        tags.feed(text)
        tags.close()
        root = next((tag for tag in _ROOTS if tag in tags.seen), None)
        extractor = _Extractor(text, root)
        extractor.feed(text)
        extractor.finish()
        blocks = tuple(extractor.blocks)
        title = extractor.title or next(
            (b.text for b in blocks if b.kind == "heading" and b.level == 1), stem(path)
        )
        return ParsedDocument(title, blocks)
