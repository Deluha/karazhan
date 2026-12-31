"""Shade of Aran: what of a passage is embedded, and embedding what a tower has no vector for."""

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from karazhan import _moroes
from karazhan._embedders import DEFAULT_MODEL, EMBEDDERS, Embedded, Embedder, unavailable
from karazhan._errors import KarazhanError, printable
from karazhan._parsers import stem

if TYPE_CHECKING:
    from karazhan._tower import Layout

logger = logging.getLogger(__name__)

# The values of [embedding] model that are not the name of an embedder.
AUTO = "auto"  # the default model when it can run, else nothing
NONE = "none"
TEMPLATE_VERSION = 1  # of ``passage_text``: it goes into the fingerprint beside the model
BATCH_SIZE = 32  # passages embedded and written in one transaction

NOTHING_EMBEDS = (
    f'the embedding model is "{NONE}"; set [embedding] model in config.toml or'
    " KARAZHAN_EMBEDDING_MODEL"
)
STALE_VECTORS = 'the vectors were made by another model or setting; run "karazhan sync --reembed"'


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
    """The text of a passage as it is embedded: its title, its headings and its own words."""
    lines = (embedded_title(title, path, heading_path), " > ".join(heading_path), text)
    return "\n".join(line for line in lines if line)


def retitled(old: tuple[str, str], new: tuple[str, str], heading_path: Sequence[str]) -> bool:
    """Whether a passage that keeps its headings and text is to be embedded again, as its
    document went from the title and path ``old`` to ``new``.

    A title that stays the same never is: a file renamed to another name than its title's would
    else be told apart from the file that was named after it.
    """
    return old[0] != new[0] and embedded_title(*old, heading_path) != embedded_title(
        *new, heading_path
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
    if why := unavailable(name):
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


def _embed_batch(embedder: Embedder, texts: Sequence[str]) -> Embedded:
    try:
        return embedder.embed_documents(texts)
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
    them all and records the new fingerprint in one transaction.
    """
    fingerprint = _moroes.read_fingerprint(connection, layout)
    wanted = _fingerprint(embedder)
    current = {**fingerprint, "embedding": wanted}
    if reembed:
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
        embedded = _embed_batch(embedder, texts)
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
