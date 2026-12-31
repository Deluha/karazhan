"""Medivh, the query engine: a question searched by its words (Attumen) and by its meaning (Shade
of Aran), the two rankings fused, and what a search returns."""

import functools
import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import overload

from karazhan import _aran, _attumen, _moroes
from karazhan._errors import JSON_SCHEMA_VERSION, KarazhanError
from karazhan._parsers import require_types

logger = logging.getLogger(__name__)

# The ways to search. ``auto`` is hybrid when the tower's vectors can be used, else lexical; a
# search says which one ran, so never ``auto``.
AUTO = "auto"
HYBRID = "hybrid"
LEXICAL = "lexical"
VECTOR = "vector"
SEARCH_MODES = (AUTO, HYBRID, LEXICAL, VECTOR)  # the default first
MAX_LIMIT = 2**63 - 1  # the largest integer SQLite binds, so the largest limit a search can take
CANDIDATES = 20  # the passages each side of a hybrid search gives the fusion, at least
# Reciprocal rank fusion with its standard constant and equal weights (ROADMAP.md, Phase 9).
RRF_CONSTANT = 60


@dataclass(frozen=True)
class SearchResult:
    """A passage a search found, with where it is and which version of the content it came from.

    ``citation`` names it as ``SOURCE/PATH:START-END``, or ``SOURCE/PATH:N`` when it is one line;
    the path is the document's in its source, with ``/`` between folders. ``score`` is higher for a
    better result and compares only between the results of one query: the negated BM25 in a lexical
    search, the cosine of the query's vector and the passage's in a vector search, and in a hybrid
    search the sum of 1 / (60 + rank) over its ranks in the two, so it says nothing of how well the
    passage matches. ``snippet`` is the part of the text around the match, or for a passage that
    only its meaning found its first words, cut with ``...``. ``content_hash`` and ``synced_at``
    are the document's; ``revision`` and ``revision_dirty`` the source's as of its last sync, None
    for a folder, so a surface can tell that the source has changed since.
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


@dataclass(frozen=True)
class SearchResults(Sequence[SearchResult]):
    """What a search found: a sequence of ``SearchResult``s, best first.

    ``query`` is the question as asked and ``mode`` the way of searching that ran: ``"hybrid"``,
    ``"lexical"`` or ``"vector"``. ``to_dict()`` is the ``--json`` document of ``search``.
    """

    query: str
    mode: str
    results: tuple[SearchResult, ...]

    def __len__(self) -> int:
        return len(self.results)

    @overload
    def __getitem__(self, index: int) -> SearchResult: ...

    @overload
    def __getitem__(self, index: slice) -> tuple[SearchResult, ...]: ...

    def __getitem__(self, index: int | slice) -> SearchResult | tuple[SearchResult, ...]:
        return self.results[index]

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": JSON_SCHEMA_VERSION,
            "query": self.query,
            "mode": self.mode,
            "results": [result._fields() for result in self.results],
        }


def require_mode(mode: str) -> None:
    if mode not in SEARCH_MODES:
        raise ValueError(f"mode must be one of {', '.join(SEARCH_MODES)}, not {mode!r}")


def _fused(lexical: Sequence[_moroes.Hit], vector: Sequence[_moroes.Hit]) -> list[_moroes.Hit]:
    """Reciprocal rank fusion of two rankings: a passage scores 1 / (``RRF_CONSTANT`` + rank),
    rank from 1, for each that holds it; best first, equal scores in the order of the ids.

    A passage of both is the lexical hit, whose snippet is the text around the match.
    """
    hits: dict[int, _moroes.Hit] = {}
    scores: dict[int, float] = {}
    for ranking in (lexical, vector):
        for rank, hit in enumerate(ranking, 1):
            hits.setdefault(hit.id, hit)
            scores[hit.id] = scores.get(hit.id, 0.0) + 1 / (RRF_CONSTANT + rank)
    best = sorted(scores, key=lambda passage: (-scores[passage], passage))
    return [replace(hits[passage], score=scores[passage]) for passage in best]


def _without_asking(connection: _moroes.Connection, model: str, mode: str) -> str:
    """``mode``, or lexical for an ``auto`` with nothing to search by meaning: no model is
    configured or the tower has no vector. That needs no numpy and is no cause for a warning.
    """
    if mode == AUTO and (model == _aran.NONE or not _moroes.has_vectors(connection)):
        return LEXICAL
    return mode


def _candidates(
    connection: _moroes.Connection,
    load: Callable[[], _aran.Vectors],
    query: str,
    limit: int,
    filters: _moroes.Filters,
    mode: str,
) -> tuple[str, list[_moroes.Hit]]:
    """The mode that ran and the passages it found, best first: the ``limit`` best and, for a
    hybrid search, those after them. ``load`` gives the tower's vectors.

    An ``auto`` whose vectors cannot be loaded or whose model cannot embed the query searches by
    words, with a warning that says why; an explicit mode raises.
    """
    if mode == LEXICAL:
        return LEXICAL, _attumen.search(connection, query, limit, filters)
    if mode == VECTOR:
        return VECTOR, load().nearest(connection, query, limit, filters)
    depth = min(max(CANDIDATES, 2 * limit), MAX_LIMIT)
    try:
        near = load().nearest(connection, query, depth, filters)
    except KarazhanError as error:
        if mode == HYBRID:
            raise
        logger.warning("searched by words only: %s", error)
        return LEXICAL, _attumen.search(connection, query, limit, filters)
    return HYBRID, _fused(_attumen.search(connection, query, depth, filters), near)


def _results(hits: Sequence[_moroes.Hit], limit: int) -> tuple[SearchResult, ...]:
    """What a search returns of its candidates."""
    return tuple(search_result(hit) for hit in hits[:limit])


def search(
    connection: _moroes.Connection,
    vectors: _aran.VectorSearch,
    query: str,
    limit: int,
    *,
    sources: Sequence[str] = (),
    paths: Sequence[str] = (),
    types: Sequence[str] = (),
    mode: str = AUTO,
) -> SearchResults:
    """The best ``limit`` passages for a question in one of ``SEARCH_MODES``, best first.

    The filters narrow the passages before the limit applies: a passage must be in one of the
    ``sources`` (names), match one of the ``paths`` (``fnmatch`` globs, case-sensitive, on the
    document's path in its source) and be of one of the ``types`` (parser names); an empty filter
    narrows nothing. An unknown source raises ``SourceNotFoundError`` and an unknown type
    ``KarazhanError``, in every mode.
    """
    require_types(types)
    # One snapshot: both sides and the hits of each are of the same moment.
    with _moroes.snapshot(connection):
        _moroes.require_sources(connection, sources)
        filters = _moroes.Filters(tuple(sources), tuple(paths), tuple(types))
        ran, hits = _candidates(
            connection,
            functools.partial(vectors.load, connection),
            query,
            limit,
            filters,
            _without_asking(connection, vectors.model, mode),
        )
    return SearchResults(query, ran, _results(hits, limit))


class Retriever:
    """``search`` over one open tower for Chess Event to score, without filters.

    ``mode`` is the one that runs for every question: ``auto`` is settled here, once, and an
    explicit mode that cannot run raises here, before the first question. The vectors are loaded
    once, so passages without one are warned of once. The caller holds the snapshot.
    """

    def __init__(
        self, connection: _moroes.Connection, vectors: _aran.VectorSearch, mode: str
    ) -> None:
        self._connection = connection
        self._load = functools.cache(functools.partial(vectors.load, connection))
        mode = _without_asking(connection, vectors.model, mode)
        if mode != LEXICAL:  # a search of any word shows whether the model and the vectors work
            mode, _ = _candidates(connection, self._load, _aran.PROBE, 1, _aran.EVERY_PASSAGE, mode)
        self.mode = mode

    def retrieve(self, question: str, limit: int) -> tuple[SearchResult, ...]:
        _, hits = _candidates(
            self._connection, self._load, question, limit, _aran.EVERY_PASSAGE, self.mode
        )
        return _results(hits, limit)
