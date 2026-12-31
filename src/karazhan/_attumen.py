"""Attumen, lexical search: the index's tokenizer, query building from words, and ranking."""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass

from karazhan import _moroes
from karazhan._parsers import require_types

# Phase 7's sweep confirmed it (ROADMAP.md, Phase 7). Migration 0004 spells the same text, and a
# test pins the two together: a change of it ships as a migration that rebuilds the index.
TOKENIZER = "porter unicode61 remove_diacritics 2"
# BM25's weight of each column of the index, in its order: text, heading path, title, path.
# Phase 7's sweep confirmed them (ROADMAP.md, Phase 7).
COLUMN_WEIGHTS = (1.0, 2.0, 2.0, 1.0)
# A query uses at most this many words in all, however they are grouped: a phrase of 2,000 words
# would otherwise be one term and cost as much as 2,000. Every term holds a word, so this bounds the
# number of terms too, and no cap of its own is needed.
MAX_WORDS = 32
# The English words the any-term step leaves out: they say little about what is asked, and passages
# that only share them are noise (measured, ROADMAP.md, Phase 7). The every-term step keeps them.
STOP_WORDS: frozenset[str] = frozenset(
    "a an and are as at be but by can could did do does for from had has have how i if in into is"  # noqa: SIM905 - words read best as text
    " it its me my no not of on or our should so than that the their them then there these they"
    " this those to too was we were what when where which who why will with would you your".split()
)

# SQLite cannot bind a lone surrogate, and a NUL ends what some of its functions read: both are
# read as a space.
_UNREADABLE = re.compile("[\x00\ud800-\udfff]")
# A pair of quotes holds a phrase; a word is what is left between spaces and quotes. A quote with
# no partner matches neither, so it is skipped. A quote never ends up inside a term.
_PIECES = re.compile(r'"([^"]*)"|([^\s"]+)')
# From the first letter or digit to the last; what is around them does not hide a stop word.
_TRIMMED = re.compile(r"[^\W_](?:.*[^\W_])?", re.DOTALL)


@dataclass(frozen=True)
class SearchResult:
    """A passage a search found, with where it is and which version of the content it came from.

    ``citation`` names it as ``SOURCE/PATH:START-END``, or ``SOURCE/PATH:N`` when it is one line;
    the path is the document's in its source, with ``/`` between folders. ``score`` is higher for a
    better result and compares only between the results of one query: the negated BM25 in a lexical
    search, the cosine of the query's vector and the passage's in a vector search. ``snippet`` is
    the part of the text around the match, or in a vector search its first words, cut with ``...``.
    ``content_hash`` and ``synced_at`` are the document's; ``revision`` and ``revision_dirty`` the
    source's as of its last sync, None for a folder, so a surface can tell that the source has
    changed since.
    """

    source: str
    path: str
    title: str
    heading_path: tuple[str, ...]
    start_line: int
    end_line: int
    text: str
    snippet: str
    score: float
    content_hash: str
    synced_at: str
    revision: str | None
    revision_dirty: bool | None

    @property
    def citation(self) -> str:
        where = f"{self.source}/{self.path}"
        if self.start_line == self.end_line:
            return f"{where}:{self.start_line}"
        return f"{where}:{self.start_line}-{self.end_line}"

    def _fields(self) -> dict[str, object]:
        """The result as the ``--json`` document holds it, without a version of its own."""
        return {
            "citation": self.citation,
            "source": self.source,
            "path": self.path,
            "title": self.title,
            "heading_path": list(self.heading_path),
            "start_line": self.start_line,
            "end_line": self.end_line,
            "score": self.score,
            "snippet": self.snippet,
            "text": self.text,
            "content_hash": self.content_hash,
            "synced_at": self.synced_at,
            "revision": self.revision,
            "revision_dirty": self.revision_dirty,
        }


def search_result(hit: _moroes.Hit) -> SearchResult:
    """The result of a hit of the store, whichever search ranked it."""
    return SearchResult(
        source=hit.source,
        path=hit.path,
        title=hit.title,
        heading_path=tuple(json.loads(hit.heading_path)),
        start_line=hit.start_line,
        end_line=hit.end_line,
        text=hit.text,
        snippet=hit.snippet,
        score=hit.score,
        content_hash=hit.content_hash,
        synced_at=hit.synced_at,
        revision=hit.revision,
        revision_dirty=hit.revision_dirty,
    )


def tokenizer_fingerprint() -> dict[str, object]:
    """What decides how the index reads text, for the fingerprint."""
    return {"tokenize": TOKENIZER}


def _take_words(text: str, budget: int, token_characters: set[str]) -> tuple[str, int]:
    """``text`` cut right after its last word within ``budget``, and how many words it holds.

    A word is a run of token characters, so ``parse_config`` is two. An ASCII letter or digit is
    one, other ASCII is not, and ``token_characters`` holds the non-ASCII ones. A text within the
    budget comes back whole, with whatever follows its last word.
    """
    words, end, inside = 0, 0, False
    for index, character in enumerate(text):
        if character.isalnum() if character.isascii() else character in token_characters:
            if not inside:
                if words == budget:
                    return text[:end], words
                words, inside = words + 1, True
            end = index + 1
        else:
            inside = False
    return text, words


def build_terms(query: str) -> list[str]:
    """The FTS5 string literals of a question, in the order typed; no input is query syntax.

    Text between a pair of quotes is a phrase, and a word that ends in stars is a prefix. Each term
    is a quoted string, so ``AND``, ``NOT``, ``col:`` and the like are only words in it. A term
    without a letter or a digit is dropped and a repeated one is kept once. At most ``MAX_WORDS``
    words are used in all, a word being a run of characters that the index's tokenizer reads as
    part of a token (``parse_config`` is two): the term that goes past the limit is cut after its
    last word within it, and loses its prefix star if that shortened it, and the terms after it are
    dropped.
    """
    readable = _UNREADABLE.sub(" ", query)
    token_characters = _moroes.token_characters(
        TOKENIZER, {character for character in readable if not character.isascii()}
    )
    terms: dict[str, str] = {}  # by the casefolded literal, in order
    budget = MAX_WORDS
    for piece in _PIECES.finditer(readable):
        phrase, word = piece.groups()
        if phrase is not None:
            text, prefix = " ".join(phrase.split()), ""
        else:
            text = word.rstrip("*")
            prefix = "*" if len(text) < len(word) else ""
        cut, words = _take_words(text, budget, token_characters)
        if words == 0:
            continue
        shortened = len(cut) < len(text)
        if shortened:
            prefix = ""
        literal = f'"{cut}"{prefix}'
        if literal.casefold() not in terms:
            terms[literal.casefold()] = literal
            budget -= words
        if shortened or budget == 0:
            break
    return list(terms.values())


def _is_stop_word(term: str) -> bool:
    """Whether a term of ``build_terms`` is one stop word: a prefix or a longer phrase is not."""
    if term.endswith("*"):
        return False
    word = _TRIMMED.search(term.casefold())
    return word is not None and word.group() in STOP_WORDS


def _matches(
    connection: _moroes.Connection, query: str, limit: int, filters: _moroes.Filters
) -> list[_moroes.Hit]:
    terms = build_terms(query)
    if not terms:
        return []
    # One snapshot for both tiers and the counts between them: a sync that commits meanwhile must
    # not show a rewritten passage in its old and its new version.
    with _moroes.snapshot(connection):
        found = _moroes.search(connection, " AND ".join(terms), limit, COLUMN_WEIGHTS, filters)
        if len(found) >= limit or len(terms) < 2:
            return found
        telling = [t for t in terms if not _is_stop_word(t)] or terms
        total = _moroes.passage_count(connection)
        rare = [t for t in telling if 2 * _moroes.term_passages(connection, t) <= total]
        any_term = " OR ".join(rare or telling)
        # ``limit`` is enough: at most the passages already found leave the list.
        more = _moroes.search(connection, any_term, limit, COLUMN_WEIGHTS, filters)
    taken = {hit.id for hit in found}
    return found + [hit for hit in more if hit.id not in taken][: limit - len(found)]


def search(
    connection: _moroes.Connection,
    query: str,
    limit: int,
    *,
    sources: Sequence[str] = (),
    paths: Sequence[str] = (),
    types: Sequence[str] = (),
) -> list[SearchResult]:
    """The best ``limit`` passages for a question, best first; none when it holds no term.

    Passages with every term come first. When there are fewer than ``limit`` and the question has
    two terms or more, passages with any term fill the rest. For that, the English ``STOP_WORDS``
    are left out, unless the question holds nothing else (a phrase of several words or a prefix is
    not one). Of what is left, a term found in more than half of all the passages of the tower is
    left out too, since BM25 gives it no weight and it makes the search slow, unless every one is
    that common. The count is of all passages, not of the ones a filter keeps.

    The filters narrow the passages before the limit applies: a passage must be in one of the
    ``sources`` (names), match one of the ``paths`` (``fnmatch`` globs, case-sensitive, on the
    document's path in its source) and be of one of the ``types`` (parser names); an empty filter
    narrows nothing. An unknown source raises ``SourceNotFoundError`` and an unknown type
    ``KarazhanError``.
    """
    require_types(types)
    _moroes.require_sources(connection, sources)
    filters = _moroes.Filters(tuple(sources), tuple(paths), tuple(types))
    return [search_result(hit) for hit in _matches(connection, query, limit, filters)]
