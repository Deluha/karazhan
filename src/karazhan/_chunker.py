"""The Curator's chunker: a parsed document cut into heading-aware passages with a size target."""

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import accumulate

from karazhan._parsers import Block, ParsedDocument

CHUNKER_VERSION = 1
# Provisional until the embedding model of Phase 8 sets the input limit (ROADMAP.md, *Phase 4*).
UNIT = "words"
TARGET = 200
MAX = 300
OVERLAP = 40

_HEADING = "heading"
_WORD = re.compile(r"\S+")
_SENTENCE_END = re.compile(r"[.!?][\"')\]]*$")
# These kinds are never cut: a cut fence, table or list item no longer reads as one.
_WHOLE = frozenset({_HEADING, "code", "table", "list_item"})


def chunker_fingerprint() -> dict[str, object]:
    """What decides a passage, for the fingerprint: a change of any of it re-chunks a document."""
    return {
        "version": CHUNKER_VERSION,
        "unit": UNIT,
        "target": TARGET,
        "max": MAX,
        "overlap": OVERLAP,
    }


@dataclass(frozen=True)
class Passage:
    """A run of blocks of one section: its heading path, 1-based inclusive lines and text."""

    ordinal: int  # 0-based position in the document
    heading_path: tuple[str, ...]  # the common prefix of its blocks' paths
    start_line: int
    end_line: int
    text: str
    content_hash: str  # the passage's identity across syncs
    # More than MAX words that nothing could cut: a fence, table or list item with its heading, one
    # line of a verbatim source (Markdown, text, reStructuredText) with its heading, or headings
    # that leave no room under the cap (headings are never cut).
    oversized: bool


@dataclass(frozen=True)
class _Atom:
    """A block, or the piece of one: what the chunker places whole."""

    kind: str
    start_line: int
    end_line: int
    text: str
    heading_path: tuple[str, ...]
    splittable: bool  # its text maps onto its lines, so a passage may start with its last lines
    words: int
    section: int  # a passage never holds atoms of two sections


@dataclass
class _Run:
    """Atoms that travel together, with the last line they reach and their words."""

    atoms: list[_Atom]
    end: int
    words: int

    def extend(self, other: "_Run") -> None:
        self.atoms += other.atoms
        self.end = max(self.end, other.end)
        self.words += other.words


def content_hash(heading_path: tuple[str, ...], text: str) -> str:
    """The identity of a passage: its heading path and its text, nothing about where it sits."""
    head = json.dumps(list(heading_path), ensure_ascii=False)
    # A docstring may hold an escaped lone surrogate, which UTF-8 refuses.
    return hashlib.sha256(f"{head}\n{text}".encode("utf-8", "surrogatepass")).hexdigest()


def _sections(blocks: Sequence[Block]) -> list[int]:
    """The section each block is in: a level 1 or 2 heading opens a new one.

    Counting the headings, not comparing their titles, keeps two ``## Notes`` apart and lets the
    ``###`` headings under a ``#`` merge. A document with no heading blocks (Python) is cut where
    the first two names of a block's path change: a top-level definition and each of its members.
    """
    headed = any(block.kind == _HEADING for block in blocks)
    sections: list[int] = []
    current = 0
    scope: tuple[str, ...] = ()
    for block in blocks:
        if headed:
            current += block.kind == _HEADING and block.level <= 2
        elif block.heading_path[:2] != scope:
            scope = block.heading_path[:2]
            current += 1
        sections.append(current)
    return sections


def _first_limit(welded: int) -> int:
    """The words the first piece of a block may hold beside the ``welded`` words of its headings."""
    return max(1, min(TARGET, MAX - welded))


def _pieces(block: Block, section: int, welded: int, *, cut_lines: bool) -> list[_Atom]:
    """The lines of an over-long block cut into pieces of at most TARGET words, where they allow.

    The first piece leaves room for the ``welded`` words of the headings that go with it. A single
    line over the cap stays whole in a verbatim source; elsewhere (``cut_lines``) it is cut at
    words, each piece citing the line.
    """
    rows = block.text.split("\n")
    runs: list[tuple[int, int]] = []
    first = 0
    words = 0
    for i, row in enumerate(rows):
        count = len(row.split())
        if i > first and words + count > (TARGET if runs else _first_limit(welded)):
            runs.append((first, i))
            first, words = i, 0
        words += count
    runs.append((first, len(rows)))
    pieces: list[_Atom] = []
    for first, last in runs:
        piece = rows[first:last]
        while piece and not piece[0].strip():
            piece = piece[1:]
            first += 1
        while piece and not piece[-1].strip():
            piece = piece[:-1]
        if piece:
            text = "\n".join(piece)
            start = block.start_line + first
            line = replace(block, text=text, start_line=start, end_line=start + len(piece) - 1)
            held = 0 if pieces else welded
            if cut_lines and len(text.split()) > MAX - held:
                pieces.extend(_word_pieces(line, section, held))
            else:
                pieces.append(_atom(line, section, splittable=True))
    return pieces


def _word_pieces(block: Block, section: int, welded: int) -> list[_Atom]:
    """The text of an over-long block cut into pieces of at most TARGET words, all citing its lines.

    The first piece leaves room for the ``welded`` words of headings. A piece ends at a sentence
    end when one lies in the second half of its range, else at a space.
    """
    text = block.text
    spans = [match.span() for match in _WORD.finditer(text)]
    pieces: list[_Atom] = []
    first = 0
    while first < len(spans):
        limit = TARGET if pieces else _first_limit(welded)
        last = min(first + limit, len(spans))
        if last < len(spans):
            # Stay above ``first``: with a budget of 1 the range would reach ``spans[-1]``.
            ends = range(last, max(first, first + limit // 2 - 1), -1)
            last = next(
                (
                    end
                    for end in ends
                    if _SENTENCE_END.search(text[spans[end - 1][0] : spans[end - 1][1]])
                ),
                last,
            )
        piece = text[spans[first][0] : spans[last - 1][1]]
        pieces.append(
            _atom(replace(block, text=piece), section, splittable=False, words=last - first)
        )
        first = last
    return pieces


def _atom(block: Block, section: int, *, splittable: bool, words: int | None = None) -> _Atom:
    return _Atom(
        block.kind,
        block.start_line,
        block.end_line,
        block.text,
        block.heading_path,
        splittable,
        len(block.text.split()) if words is None else words,
        section,
    )


def _atoms(document: ParsedDocument, prefix: list[int], *, verbatim: bool) -> list[_Atom]:
    """The blocks as atoms, each cut that would pass the cap with the headings welded to it.

    ``prefix`` holds the words of the source lines up to each line, for a verbatim parser: there a
    heading counts as its source line does, with its ``#``.
    """
    atoms: list[_Atom] = []
    chain: tuple[int, int, int] | None = None  # section, first line and words of the headings above
    for block, section in zip(document.blocks, _sections(document.blocks), strict=True):
        if block.kind == _HEADING:
            _, first_line, heading_words = (
                chain if chain and chain[0] == section else (0, block.start_line, 0)
            )
            chain = (section, first_line, heading_words + len(block.text.split()))
            atoms.append(_atom(block, section, splittable=False))
            continue
        welded = 0
        if chain and chain[0] == section:
            welded = prefix[block.start_line - 1] - prefix[chain[1] - 1] if verbatim else chain[2]
        chain = None
        words = len(block.text.split())
        # Only a comment's text can map line for line; a docstring is cleaned and may hold escapes.
        mapped = verbatim or (
            block.kind == "comment" and block.text.count("\n") == block.end_line - block.start_line
        )
        if block.kind in _WHOLE or words + welded <= MAX:
            atoms.append(_atom(block, section, splittable=mapped and block.kind not in _WHOLE))
        else:
            if mapped:
                atoms.extend(_pieces(block, section, welded, cut_lines=not verbatim))
            else:
                atoms.extend(_word_pieces(block, section, welded))
    return atoms


def _units(atoms: list[_Atom]) -> list[_Run]:
    """The atoms grouped into what a passage may not come between: a heading and what follows it."""
    units: list[_Run] = []
    for atom in atoms:
        cell = _Run([atom], atom.end_line, atom.words)
        last = units[-1].atoms[-1] if units else None
        # A heading goes with what follows it, unless a level 1 or 2 heading lies between.
        if last and last.kind == _HEADING and last.section == atom.section:
            units[-1].extend(cell)
        else:
            units.append(cell)
    return units


def common_prefix(paths: list[tuple[str, ...]]) -> tuple[str, ...]:
    """The heading path that all of ``paths`` begin with."""
    prefix = paths[0]
    for path in paths[1:]:
        shared = 0
        while shared < min(len(prefix), len(path)) and prefix[shared] == path[shared]:
            shared += 1
        prefix = prefix[:shared]
    return prefix


def chunk(document: ParsedDocument, lines: Sequence[str], *, verbatim: bool) -> tuple[Passage, ...]:
    """The passages of ``document``, whose source is ``lines``.

    ``verbatim`` is the parser's: a passage is then the source lines of its range, else the joined
    text of its blocks. Extracted text is cut at block boundaries and, inside a block over the cap,
    at words, so two passages of such a document may cite the same lines. See ``ROADMAP.md``,
    *Phase 4*.
    """
    # Words of the source from one line to another, so the cap holds for the text with its gaps.
    prefix = [0, *accumulate(len(line.split()) for line in lines)] if verbatim else []
    atoms = _atoms(document, prefix, verbatim=verbatim)
    if not atoms:
        return ()

    def size(first: int, end: int, summed: int) -> int:
        return prefix[end] - prefix[first - 1] if verbatim else summed

    runs: list[_Run] = []
    for unit in _units(atoms):
        current = runs[-1] if runs else None
        # A unit that still ends in a heading has nothing after it in its section: it stands alone.
        if current and (
            unit.atoms[-1].kind == _HEADING
            or current.atoms[-1].section != unit.atoms[0].section
            or size(
                current.atoms[0].start_line,
                max(current.end, unit.end),
                current.words + unit.words,
            )
            > TARGET
        ):
            current = None
        if current:
            current.extend(unit)
        else:
            runs.append(unit)

    passages: list[Passage] = []
    for ordinal, run in enumerate(runs):
        first = run.atoms[0]
        start = first.start_line
        overlap: list[str] = []
        before = runs[ordinal - 1].atoms[-1] if ordinal else None
        if (
            before
            and before.splittable
            and first.kind != _HEADING
            and before.heading_path == first.heading_path
        ):
            # The cap counts the overlap, and the gap between the two blocks when it is in the text.
            room = MAX - size(before.end_line + 1, run.end, run.words)
            overlap = _trailing_lines(before.text.split("\n"), min(OVERLAP, room))
            if overlap:
                start = before.end_line - len(overlap) + 1
        if verbatim:
            text = "\n".join(lines[start - 1 : run.end])
        else:
            parts = ["\n".join(overlap)] if overlap else []
            text = "\n\n".join([*parts, *(atom.text for atom in run.atoms)])
        path = common_prefix([atom.heading_path for atom in run.atoms])
        oversized = size(first.start_line, run.end, run.words) > MAX
        passages.append(
            Passage(ordinal, path, start, run.end, text, content_hash(path, text), oversized)
        )
    return tuple(passages)


def _trailing_lines(rows: list[str], limit: int) -> list[str]:
    """The last whole lines of ``rows`` that hold at most ``limit`` words, not starting blank."""
    taken = 0
    used = 0
    for row in reversed(rows):
        count = len(row.split())
        if used + count > limit:
            break
        used += count
        taken += 1
    chosen = rows[len(rows) - taken :]
    while chosen and not chosen[0].strip():
        chosen = chosen[1:]
    return chosen
