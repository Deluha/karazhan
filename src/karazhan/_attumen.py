"""Attumen, lexical search: the index's tokenizer, query building from words, and ranking."""

import re
import unicodedata

from karazhan import _moroes

# Provisional until Phase 7 sweeps it (ROADMAP.md, Phase 6). Migration 0004 spells the same text,
# and a test pins the two together: a change of it ships as a migration that rebuilds the index.
TOKENIZER = "porter unicode61 remove_diacritics 2"
# BM25's weight of each column of the index, in its order: text, heading path, title, path.
# Provisional, like the tokenizer.
COLUMN_WEIGHTS = (1.0, 2.0, 2.0, 1.0)
MAX_TERMS = 32

# SQLite cannot bind a lone surrogate, and a NUL ends what some of its functions read: both are
# read as a space.
_UNREADABLE = re.compile("[\x00\ud800-\udfff]")
# A pair of quotes holds a phrase; a word is what is left between spaces and quotes. A quote with
# no partner matches neither, so it is skipped. A quote never ends up inside a term.
_PIECES = re.compile(r'"([^"]*)"|([^\s"]+)')


def tokenizer_fingerprint() -> dict[str, object]:
    """What decides how the index reads text, for the fingerprint."""
    return {"tokenize": TOKENIZER}


def _has_token_character(text: str) -> bool:
    """Whether the index's tokenizer can find a token in ``text``.

    The categories are those of unicode61: letters, numbers and private use.
    """
    return any(
        (category := unicodedata.category(character))[0] in "LN" or category == "Co"
        for character in text
    )


def build_terms(query: str) -> list[str]:
    """The FTS5 string literals of a question, in the order typed; no input is query syntax.

    Text between a pair of quotes is a phrase, and a word that ends in stars is a prefix. Each term
    is a quoted string, so ``AND``, ``NOT``, ``col:`` and the like are only words in it. A term
    without a letter or a digit is dropped, a repeated one is kept once, and at most ``MAX_TERMS``
    are used.
    """
    terms: dict[str, str] = {}  # by the casefolded literal, in order
    for piece in _PIECES.finditer(_UNREADABLE.sub(" ", query)):
        phrase, word = piece.groups()
        if phrase is not None:
            text, prefix = " ".join(phrase.split()), ""
        else:
            text = word.rstrip("*")
            prefix = "*" if len(text) < len(word) else ""
        if not _has_token_character(text):
            continue
        literal = f'"{text}"{prefix}'
        terms.setdefault(literal.casefold(), literal)
        if len(terms) == MAX_TERMS:
            break
    return list(terms.values())


def search(connection: _moroes.Connection, query: str, limit: int) -> list[_moroes.Hit]:
    """The best ``limit`` passages for a question, best first; none when it holds no term.

    Passages with every term come first. When there are fewer than ``limit`` and the question has
    two terms or more, passages with any term fill the rest. For that, a term found in more than
    half of all the passages of the tower is left out, since BM25 gives it no weight and it makes
    the search slow, unless every term is that common. The count is of all passages, not of the
    ones a filter keeps.
    """
    terms = build_terms(query)
    if not terms:
        return []
    found = _moroes.search(connection, " AND ".join(terms), limit, COLUMN_WEIGHTS)
    if len(found) >= limit or len(terms) < 2:
        return found
    total = _moroes.counts(connection)[2]
    rare = [t for t in terms if 2 * _moroes.term_passages(connection, t) <= total]
    any_term = " OR ".join(rare or terms)
    # ``limit`` is enough: at most the passages already found leave the list.
    more = _moroes.search(connection, any_term, limit, COLUMN_WEIGHTS)
    taken = {hit.id for hit in found}
    return found + [hit for hit in more if hit.id not in taken][: limit - len(found)]
