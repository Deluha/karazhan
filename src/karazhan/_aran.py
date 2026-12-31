"""Shade of Aran: what of a passage is embedded, embedding what a tower has no vector for, and
exact cosine search over the vectors.

``numpy`` is imported only inside functions: it comes with the ``embeddings`` extra, and the core
does not have it.
"""

import json
import logging
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, cast

from karazhan import _moroes
from karazhan._attumen import SearchResult, search_result
from karazhan._embedders import DEFAULT_MODEL, EMBEDDERS, NEEDS_EXTRA, Embedder, unavailable
from karazhan._errors import KarazhanError, printable
from karazhan._parsers import require_types, stem

if TYPE_CHECKING:
    import numpy as np
    from numpy.typing import NDArray

    from karazhan._tower import Layout

logger = logging.getLogger(__name__)

# The values of [embedding] model that are not the name of an embedder.
AUTO = "auto"  # the default model when it can run, else nothing
NONE = "none"
TEMPLATE_VERSION = 1  # of ``passage_text``: it goes into the fingerprint beside the model
BATCH_SIZE = 32  # passages embedded and written in one transaction
PROBE = "karazhan"  # embedded to see that a model runs, before the vectors it replaces are deleted
SNIPPET_WORDS = 24  # of a passage that a vector search shows, as lexical search shows 24 tokens
SNIPPET_CHARACTERS = 400  # at most: minified or unspaced text has few words and no end
EVERY_PASSAGE = _moroes.Filters()  # filters that narrow nothing

NOTHING_EMBEDS = (
    f'the embedding model is "{NONE}"; set [embedding] model in config.toml or'
    " KARAZHAN_EMBEDDING_MODEL"
)
STALE_VECTORS = 'the vectors were made by another model or setting; run "karazhan sync --reembed"'
NO_VECTORS = 'the tower has no vectors; run "karazhan model pull", then "karazhan sync"'


@dataclass(frozen=True)
class EmbeddingReport:
    """What a sync embedded; ``to_dict()`` is its part of the ``--json`` document of ``sync``.

    ``model`` is the embedder's name, ``embedded`` the passages this sync embedded and
    ``truncated`` those of them that were longer than the model reads, so that only their start is
    in their vector. ``vectors`` is what the tower holds afterwards.
    """

    model: str
    embedded: int
    truncated: int
    vectors: int

    def to_dict(self) -> dict[str, object]:
        return {
            "model": self.model,
            "embedded": self.embedded,
            "truncated": self.truncated,
            "vectors": self.vectors,
        }


def embedded_title(title: str, path: str, heading_path: Sequence[str]) -> str:
    """A document's title as a passage of it is embedded with it; "" when it is left out.

    It is left out when the heading path starts with it, and when it is the file name, which is
    the title of a document that names none: a renamed file must not be embedded again.
    """
    if title in (stem(path), PurePosixPath(path).name) or tuple(heading_path[:1]) == (title,):
        return ""
    return title


def passage_text(title: str, path: str, heading_path: Sequence[str], text: str) -> str:
    """The text of a passage as it is embedded: a line that says where it stands, from the title
    down through its headings, then its own words.
    """
    above = [part for part in (embedded_title(title, path, heading_path), *heading_path) if part]
    return "\n".join([" > ".join(above), text] if above else [text])


def retitled(old: tuple[str, str], new: tuple[str, str], heading_path: Sequence[str]) -> bool:
    """Whether a passage that keeps its headings and text is to be embedded again, as its
    document went from the title and path ``old`` to ``new``.

    A title that stays the same never is: a file renamed to another name than its title's would
    else be told apart from the file that was named after it. A title that changes under one path
    always is: the vector may have been made under an earlier path, so the current one cannot tell
    what title it holds.
    """
    return old[0] != new[0] and (
        old[1] == new[1] or embedded_title(*old, heading_path) != embedded_title(*new, heading_path)
    )


def embedder_for(model: str, *, required: bool = False) -> Embedder | None:
    """The embedder that runs for the configured ``model``; None when nothing is to be embedded.

    A named model that cannot run here is an error that names the remedy, and so is nothing to
    embed with when ``required``. Loading the model waits for the first text.
    """
    if model == NONE:
        if required:
            raise KarazhanError(NOTHING_EMBEDS)
        return None
    name = DEFAULT_MODEL if model == AUTO else model
    try:
        why = unavailable(name)
    except KarazhanError as error:  # no folder for a cache, so no model can be pulled
        why = str(error)
    if why:
        if required or model != AUTO:
            raise KarazhanError(why)
        return None
    return EMBEDDERS[name]()


def _fingerprint(embedder: Embedder) -> dict[str, object]:
    """What decides the vectors an embedder makes of a tower's passages."""
    return {**embedder.fingerprint(), "template": TEMPLATE_VERSION}


def stale_vectors(fingerprint: dict[str, object], vectors: int, model: str) -> int:
    """How many of a tower's ``vectors`` the configured ``model`` did not make: all or none.

    With ``auto`` that is the default model, whether it can run here or not; with ``none`` no
    model is configured, so no vector is stale.
    """
    if model == NONE or not vectors:
        return 0
    wanted = _fingerprint(EMBEDDERS[DEFAULT_MODEL if model == AUTO else model]())
    return 0 if fingerprint.get("embedding") == wanted else vectors


def require_embedder(model: str) -> Embedder:
    """The embedder of a vector search for the configured ``model``; an error that names the remedy
    when there is none, and when ``numpy``, which the search itself needs, is not there.
    """
    embedder = cast("Embedder", embedder_for(model, required=True))  # required: never None
    try:
        import numpy

        numpy.empty(0)  # a folder left behind by an uninstall can be imported too, and is empty
    except ModuleNotFoundError as error:
        raise KarazhanError(NEEDS_EXTRA) from error
    except Exception as error:  # a broken install can raise anything
        said = printable(" ".join(str(error).split()))
        raise KarazhanError(f"cannot load the embeddings extra: {said}") from error
    return embedder


@contextmanager
def _running(embedder: Embedder) -> Iterator[None]:
    """Whatever the model raises in the block, as an error of one line that names it."""
    try:
        yield
    except KarazhanError:
        raise
    except Exception as error:  # onnxruntime's errors share no narrower base
        said = printable(" ".join(str(error).split()))
        raise KarazhanError(f"cannot embed with {embedder.name}: {said}") from error


def _warn_truncated(embedder: Embedder, truncated: int) -> None:
    # An embedder that cuts a text off has its limit in its fingerprint.
    limit = embedder.fingerprint().get("max_tokens")
    what = f"the {limit} tokens {embedder.name} reads" if limit else f"{embedder.name} reads"
    if truncated == 1:
        logger.warning("1 passage is longer than %s; only its start is in its vector", what)
    elif truncated:
        logger.warning(
            "%d passages are longer than %s; only their start is in their vector", truncated, what
        )


def embed(
    connection: _moroes.Connection,
    layout: "Layout",
    embedder: Embedder,
    progress: logging.Logger,
    *,
    reembed: bool,
) -> EmbeddingReport:
    """Embed every passage of the tower that has no vector; the caller holds the writer.

    Each batch is read, embedded and written in one transaction of its own, and no read stays
    open between two, so an interrupted run resumes where it stopped and the log can be folded as
    it goes. The fingerprint is written with the first vectors of a tower that has none. Vectors of
    another fingerprint are left as they are, with a warning, unless ``reembed``, which deletes
    them all and records the new fingerprint in one transaction, once the model has embedded a
    first text.
    """
    fingerprint = _moroes.read_fingerprint(connection, layout)
    wanted = _fingerprint(embedder)
    current = {**fingerprint, "embedding": wanted}
    if reembed:
        with _running(embedder):
            embedder.embed_query(PROBE)  # a model that cannot run leaves the old vectors
        _moroes.drop_vectors(connection, current)
        fingerprint = current
    held = _moroes.vector_counts(connection)[0]
    if held and fingerprint.get("embedding") != wanted:
        logger.warning(STALE_VECTORS)
        return EmbeddingReport(embedder.name, 0, 0, held)
    total = _moroes.unembedded_count(connection)
    done = truncated = after = 0
    while pending := _moroes.unembedded_passages(connection, after, BATCH_SIZE):
        texts = [passage_text(p.title, p.path, json.loads(p.heading_path), p.text) for p in pending]
        with _running(embedder):
            embedded = embedder.embed_documents(texts)
        rows = [
            (passage.id, cut, vector)
            for passage, cut, vector in zip(
                pending, embedded.truncated, embedded.vectors, strict=True
            )
        ]
        _moroes.add_vectors(connection, rows, None if held or done else current)
        after = pending[-1].id
        done += len(pending)
        truncated += sum(embedded.truncated)
        progress.info("embedding: %d/%d", done, total)
    _warn_truncated(embedder, truncated)
    return EmbeddingReport(embedder.name, done, truncated, held + done)


def _snippet(text: str) -> str:
    """The first words of a passage: a vector search has no words of a match to show."""
    words = text.split()
    shown = " ".join(words[:SNIPPET_WORDS])[:SNIPPET_CHARACTERS]
    return shown + ("..." if len(shown) < len(" ".join(words)) else "")


@dataclass(frozen=True)
class Vectors:
    """The vectors of a tower as of one state of it, ready to be searched.

    Row ``i`` of ``matrix`` is the unit vector of the passage ``ids[i]``; ``unembedded`` passages
    have none. ``marker`` is the store's mark of the state.
    """

    embedder: Embedder
    marker: tuple[int, int]
    ids: "NDArray[np.int64]"
    matrix: "NDArray[np.float32]"
    unembedded: int

    def nearest(
        self,
        connection: _moroes.Connection,
        query: str,
        limit: int,
        filters: _moroes.Filters = EVERY_PASSAGE,
    ) -> list[SearchResult]:
        """The ``limit`` passages within ``filters`` whose vectors have the highest cosine with
        the query's, best first; equal ones in the order of their ids. None for a blank query.

        The caller holds the snapshot the vectors were loaded in.
        """
        if not query.strip():
            return []
        import numpy as np

        with _running(self.embedder):
            vector = np.frombuffer(self.embedder.embed_query(query), "<f4")
        # Both are unit vectors, so the dot product is the cosine. Not ``matrix @ vector``: BLAS
        # rounds a row by where it stands, and equal vectors must tie.
        scores = np.einsum("ij,j->i", self.matrix, vector)
        ids = self.ids
        if filters != EVERY_PASSAGE:
            allowed = np.fromiter(_moroes.filtered_passages(connection, filters), np.int64)
            kept = np.isin(ids, allowed, assume_unique=True)
            ids, scores = ids[kept], scores[kept]
        count = min(limit, len(ids))  # the limit may be far past what numpy takes as an index
        if not count:
            return []
        # Every row that scores as high as the last one that fits, so that ties at the cut go by id.
        near = np.flatnonzero(scores >= np.partition(scores, -count)[-count])
        best = near[np.lexsort((ids[near], -scores[near]))][:count]
        ranked = [(int(ids[row]), float(scores[row])) for row in best]
        return [
            search_result(replace(hit, snippet=_snippet(hit.text)))
            for hit in _moroes.passages_by_id(connection, ranked)
        ]


def _read_vectors(
    connection: _moroes.Connection,
    layout: "Layout",
    embedder: Embedder,
    marker: tuple[int, int],
) -> Vectors:
    """Load the tower's vectors into one array; the caller holds the snapshot.

    A tower without vectors, or with those of another model or setting, is an error.
    """
    import numpy as np

    count = _moroes.vector_counts(connection)[0]
    if not count:
        raise KarazhanError(NO_VECTORS)
    if _moroes.read_fingerprint(connection, layout).get("embedding") != _fingerprint(embedder):
        raise KarazhanError(STALE_VECTORS)
    size = 4 * embedder.dimensions  # float32
    ids = np.empty(count, np.int64)
    data = bytearray(count * size)  # filled row by row: no second copy of the vectors
    with closing(_moroes.vector_rows(connection)) as rows:
        for row, (passage, vector) in enumerate(rows):
            if len(vector) != size:
                raise KarazhanError(
                    f"a vector in the tower does not have {embedder.dimensions} dimensions;"
                    ' run "karazhan sync --reembed"'
                )
            ids[row] = passage
            data[row * size : (row + 1) * size] = vector
    matrix = np.frombuffer(data, "<f4").reshape(count, embedder.dimensions)
    # Every vector goes with its passage, so the difference is those without one; two counts are
    # far cheaper than looking each passage up.
    unembedded = max(_moroes.passage_count(connection) - count, 0)
    return Vectors(embedder, marker, ids, matrix, unembedded)


class VectorSearch:
    """Shade of Aran's search over one open tower, for the configured ``model``.

    It keeps the loaded model and the vectors in memory between searches, and loads the vectors
    again once the tower has changed.
    """

    def __init__(self, layout: "Layout", model: str) -> None:
        self._layout = layout
        self._model = model
        self._embedder: Embedder | None = None
        self._vectors: Vectors | None = None

    def load(self, connection: _moroes.Connection) -> Vectors:
        """The vectors as the caller's snapshot sees them, to search within that snapshot.

        A ``KarazhanError`` that names the remedy when there is nothing to embed a query with, no
        vector, or vectors of another model or setting. Passages without a vector are warned of.
        """
        if self._embedder is None:
            self._embedder = require_embedder(self._model)
        marker = _moroes.change_marker(connection)
        if self._vectors is None or self._vectors.marker != marker:
            self._vectors = None  # the old array must not stay in memory beside the new one
            self._vectors = _read_vectors(connection, self._layout, self._embedder, marker)
        missing = self._vectors.unembedded
        if missing == 1:
            logger.warning('1 passage has no vector yet; run "karazhan sync"')
        elif missing:
            logger.warning('%d passages have no vector yet; run "karazhan sync"', missing)
        return self._vectors

    def search(
        self,
        connection: _moroes.Connection,
        query: str,
        limit: int,
        *,
        sources: Sequence[str] = (),
        paths: Sequence[str] = (),
        types: Sequence[str] = (),
    ) -> list[SearchResult]:
        """The ``limit`` passages nearest the query, narrowed by the filters as lexical search
        narrows them, and with its errors for a source or a type that there is not.
        """
        require_types(types)
        # One snapshot: the vectors, the filtered ids and the hits are of the same moment.
        with _moroes.snapshot(connection):
            _moroes.require_sources(connection, sources)
            filters = _moroes.Filters(tuple(sources), tuple(paths), tuple(types))
            return self.load(connection).nearest(connection, query, limit, filters)
