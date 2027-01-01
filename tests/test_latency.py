"""The latency check of the design envelope: search over 100,000 passages, by words, by meaning and
by both, in a warm process and as one command.

It builds a tower of generated text, so it runs only on request (``KARAZHAN_LATENCY=1``) and in the
``ci-latency`` job. The envelope says the 95th percentile of a lexical search stays under 100 ms;
the check allows twice that, so that a busy shared runner does not fail a change that kept the
promise.

The vector and hybrid searches run on random unit vectors of the default model's 384 dimensions, and
the query's vector is random too: what is timed is the tower's share, the load of the vectors, the
two rankings and their fusion, not a model. The envelope gives a hybrid search 500 ms, which is what
the check holds it to; the vector side alone is allowed half of it.

A one-shot search is timed too: ``karazhan search`` in a new process for each query, held to the
envelope's 2 s. The lexical one runs wherever the check does. The hybrid one loads the real model,
so it runs only where that is in the cache (the ``speed`` job of retrieval.yml), over random vectors
recorded as that model's, on a copy of the tower.
"""

import itertools
import json
import math
import os
import random
import statistics
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from karazhan import Tower, _aran, _moroes
from karazhan._chunker import Passage
from karazhan._embedders import (
    DEFAULT_MODEL,
    EMBEDDERS,
    Embedder,
    HashingEmbedder,
    unavailable,
)
from karazhan._moroes import DocumentRecord
from karazhan._tower import EMBEDDING_MODEL_ENV, Layout
from tests._towers import fresh_tower, writing

if TYPE_CHECKING:
    import numpy as np

pytestmark = pytest.mark.skipif(
    os.environ.get("KARAZHAN_LATENCY") != "1",
    reason="the latency check builds a 100,000-passage tower; set KARAZHAN_LATENCY=1 to run it",
)

SEED = 20261217
DOCUMENTS = 10_000
PASSAGES_PER_DOCUMENT = 10
WORDS_PER_PASSAGE = 200
WARM_UP = 20
TIMED = 200
LIMIT = 10
ENVELOPE_MS = 100.0
MARGIN = 2.0  # the confirmed loose margin: CI runners are shared and slower than a laptop
DIMENSIONS = 384  # of the default model's vectors
HYBRID_ENVELOPE_MS = 500.0
VECTOR_SHARE_MS = HYBRID_ENVELOPE_MS / 2
VECTOR_BATCH = 10_000
ONE_SHOT_RUNS = 10
ONE_SHOT_ENVELOPE_MS = 2000.0  # interpreter start, model load and vector load included
# Read before conftest.py points each test at a cache that holds no model.
CACHE = os.environ.get("KARAZHAN_CACHE")

# The most frequent words of English prose and of questions, in rank order: they are in nearly every
# passage, so a query made of them is the worst case for the index.
COMMON = (  # noqa: SIM905 - a word list reads best as one string
    "the of and to a in is that it for how do i what you with on this be are as can or if from "
    "by not an at have when which use will your one all there but more so was they about has "
    "should where why does would into out their been then these other than also each"
).split()
# Words of the subject matter, at the ranks below the function words.
TECHNICAL = (  # noqa: SIM905 - a word list reads best as one string
    "configure config configuration conflict connection server client database cache index "
    "search query parse parser source tower document passage heading path file folder install "
    "setup error log value setting option command session token request response schema "
    "migration backup sync update remove create delete list export import format version "
    "release package module function class method variable thread process memory network "
    "timeout retry default limit filter result score ranking storage write read lock"
).split()
IDENTIFIERS = [
    "parse_config",
    "build_index",
    "open_tower",
    "sync_source",
    "max_file_size",
    "journal.mode",
    "tower.search",
    "http.client.get",
]
VERBS = ["configure", "install", "update", "remove", "export", "filter", "migrate", "parse"]
SYLLABLES = "ba be bi bo bu da de di do du ka ke ki ko ku la le li lo lu ma me mi mo mu".split()  # noqa: SIM905 - as above
RARE_WORDS = 20_000


def _vocabulary() -> tuple[list[str], list[float]]:
    """The words in rank order and the cumulative Zipf weights (a word's weight is 1 / rank)."""
    rare = ("".join(parts) for parts in itertools.product(SYLLABLES, repeat=3))
    words = [*COMMON, *TECHNICAL, *itertools.islice(rare, RARE_WORDS)]
    # An identifier ranks among the technical words, as a name in a reference page does.
    for position, identifier in enumerate(IDENTIFIERS):
        words.insert(len(COMMON) + 8 * position, identifier)
    return words, list(itertools.accumulate(1 / rank for rank in range(1, len(words) + 1)))


def _passage(ordinal: int, document: int, text: str, headings: list[str]) -> Passage:
    return Passage(
        ordinal=ordinal,
        heading_path=tuple(headings[: 1 + ordinal % 3]),
        start_line=ordinal * 10 + 1,
        end_line=ordinal * 10 + 10,
        text=text,
        content_hash=f"{document:06d}-{ordinal:02d}",
        oversized=False,
    )


def _build(root: Path) -> int:
    """Fill a tower through the store's own write path, so the index triggers fire as in a sync."""
    generator = random.Random(SEED)  # noqa: S311 - a seeded generator of test data
    words, cumulative = _vocabulary()
    layout = fresh_tower(root, "wal")
    count = 0
    with writing(layout, "wal") as connection:
        _moroes.add_source(connection, "docs", "folder", root)
        (source_id,) = connection.execute("SELECT id FROM sources").fetchone()
        for document in range(DOCUMENTS):
            drawn = generator.choices(
                words, cum_weights=cumulative, k=PASSAGES_PER_DOCUMENT * WORDS_PER_PASSAGE
            )
            headings = [" ".join(drawn[index * 3 : index * 3 + 3]) for index in range(3)]
            passages = [
                _passage(
                    ordinal,
                    document,
                    " ".join(drawn[ordinal * WORDS_PER_PASSAGE :][:WORDS_PER_PASSAGE]),
                    headings,
                )
                for ordinal in range(PASSAGES_PER_DOCUMENT)
            ]
            record = DocumentRecord(
                path="/".join((f"area{document % 50}", f"page{document}.md")),
                content_hash=f"{document:06d}",
                size=1,
                modified_ns=1,
                parser="markdown",
                parser_version=1,
                chunker_version=1,
                title=headings[0],
                encoding="utf-8",
                redaction_version="0",
            )
            _moroes.add_document(connection, source_id, record, passages)
            count += len(passages)
    return count


def _queries(generator: random.Random) -> list[tuple[str, str]]:
    """The queries with their kinds: a question, keywords, an identifier, a prefix, a phrase."""
    pick: Callable[[], str] = lambda: generator.choice(TECHNICAL)  # noqa: E731

    def question() -> str:
        return generator.choice(
            [
                f"how do I configure the {pick()} of the {pick()}",
                f"what is the {pick()} in the {pick()} and how do I use it",
                f"how to {generator.choice(VERBS)} a {pick()} when the {pick()} is not in the list",
                f"why does the {pick()} of a {pick()} fail to {generator.choice(VERBS)}",
            ]
        )

    def phrase() -> str:
        return f'"{generator.choice(["the", "of the", "how to"])} {pick()}"'

    kinds: list[tuple[str, Callable[[], str]]] = [
        ("question", question),
        ("two words", lambda: f"{pick()} {pick()}"),
        ("three words", lambda: f"{pick()} {pick()} {pick()}"),
        ("identifier", lambda: generator.choice(IDENTIFIERS)),
        ("prefix", lambda: generator.choice(["conf*", "conn*", "migr*", "conf* server"])),
        ("phrase", phrase),
    ]
    chosen = [generator.choice(kinds) for _ in range(WARM_UP + TIMED)]
    return [(kind, make()) for kind, make in chosen]


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(fraction * len(ordered)) - 1)]


FILTERED_QUERY = "how do I configure the server"  # common words: the filter prunes many matches
# Reported, not asserted, so CI logs show the cost of the known limitations (ROADMAP.md, *Attumen*):
# a filter, and a short prefix, which FTS5 expands over every word it starts (seconds each).
REPORTED: tuple[tuple[str, str, dict[str, list[str]], int], ...] = (
    ("by source", FILTERED_QUERY, {"sources": ["docs"]}, TIMED // 4),
    ("by paths", FILTERED_QUERY, {"paths": ["area7/*"]}, TIMED // 4),
    ("short prefix", "b*", {}, 5),
    ("rare+prefix", "zzzz a* b*", {}, 5),
)


def _report(line: str) -> None:
    sys.stderr.write(line + "\n")


@pytest.fixture(scope="module")
def tower(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Tower]:
    root = tmp_path_factory.mktemp("latency") / "tower"
    started = time.perf_counter()
    passages = _build(root)
    with Tower.open(root) as opened:
        _report(
            f"built {passages} passages in {time.perf_counter() - started:.1f} s;"
            f" the tower is {opened.path.stat().st_size / 1e6:.0f} MB"
        )
        assert passages == DOCUMENTS * PASSAGES_PER_DOCUMENT
        yield opened


def test_lexical_search_over_100000_passages_keeps_the_envelope(tower: Tower) -> None:
    queries = _queries(random.Random(SEED))  # noqa: S311 - a seeded generator of test data
    for _, query in queries[:WARM_UP]:
        tower.search(query, limit=LIMIT, mode="lexical")
    timings: dict[str, list[float]] = {}
    for kind, query in queries[WARM_UP:]:
        started = time.perf_counter()
        results = tower.search(query, limit=LIMIT, mode="lexical")
        timings.setdefault(kind, []).append((time.perf_counter() - started) * 1000)
        assert len(results) <= LIMIT

    every = [milliseconds for kind in timings.values() for milliseconds in kind]
    for kind, values in sorted(timings.items()):
        _report(
            f"{kind:12} n={len(values):3} p50={statistics.median(values):6.1f} ms"
            f" p95={_percentile(values, 0.95):6.1f} ms max={max(values):6.1f} ms"
        )
    p95 = _percentile(every, 0.95)
    for label, query, filters, runs in REPORTED:
        values = []
        for _ in range(runs):
            started = time.perf_counter()
            sources, paths = filters.get("sources"), filters.get("paths")
            tower.search(query, limit=LIMIT, sources=sources, paths=paths, mode="lexical")
            values.append((time.perf_counter() - started) * 1000)
        _report(
            f"{label:12} n={len(values):3} p50={statistics.median(values):6.1f} ms"
            f" p95={_percentile(values, 0.95):6.1f} ms max={max(values):6.1f} ms (not asserted)"
        )
    _report(
        f"{'all':12} n={len(every):3} p50={statistics.median(every):6.1f} ms"
        f" p95={p95:6.1f} ms max={max(every):6.1f} ms (envelope {ENVELOPE_MS:.0f} ms,"
        f" check {ENVELOPE_MS * MARGIN:.0f} ms)"
    )
    assert p95 < ENVELOPE_MS * MARGIN


class RandomQueries(HashingEmbedder):
    """An embedder of the default model's size whose vector of a query is a random one."""

    dimensions = DIMENSIONS

    def __init__(self) -> None:
        import numpy as np

        self._generator = np.random.default_rng(SEED + 1)

    def embed_query(self, text: str) -> bytes:
        return _unit_vectors(self._generator, 1)[0]


def _unit_vectors(generator: "np.random.Generator", count: int) -> list[bytes]:
    import numpy as np

    values = generator.standard_normal((count, DIMENSIONS)).astype("<f4")
    values /= np.linalg.norm(values, axis=1, keepdims=True)
    return [row.tobytes() for row in values]


def _embed_at_random(layout: Layout, fingerprint: dict[str, object]) -> None:
    """Give every passage a random unit vector, through the store's own write path."""
    import numpy as np

    generator = np.random.default_rng(SEED)
    with writing(layout, "wal") as connection:
        current = {**_moroes.read_fingerprint(connection, layout), "embedding": fingerprint}
        after = 0
        while pending := _moroes.unembedded_passages(connection, after, VECTOR_BATCH):
            vectors = _unit_vectors(generator, len(pending))
            rows = [(p.id, False, vector) for p, vector in zip(pending, vectors, strict=True)]
            _moroes.add_vectors(connection, rows, None if after else current)
            after = pending[-1].id


@pytest.fixture(scope="module")
def embedded(tower: Tower) -> None:
    """Give the tower's passages their random vectors, once for the tests that search them."""
    _embed_at_random(Layout(tower.path.parent.parent), _aran._fingerprint(RandomQueries()))


@pytest.fixture
def vectored(tower: Tower, embedded: None, monkeypatch: pytest.MonkeyPatch) -> Iterator[Tower]:
    """The embedded tower, opened so that a query's vector is a random one."""
    embedder = RandomQueries()
    monkeypatch.setitem(EMBEDDERS, HashingEmbedder.name, lambda: embedder)
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, HashingEmbedder.name)
    with Tower.open(tower.path.parent.parent) as opened:
        yield opened


def test_vector_search_over_100000_passages_keeps_its_share_of_the_envelope(
    vectored: Tower,
) -> None:
    started = time.perf_counter()
    assert len(vectored.search("cold", limit=LIMIT, mode="vector")) == LIMIT
    cold = (time.perf_counter() - started) * 1000
    for _ in range(WARM_UP):
        vectored.search("warm", limit=LIMIT, mode="vector")
    values = []
    for _ in range(TIMED):
        started = time.perf_counter()
        vectored.search("timed", limit=LIMIT, mode="vector")
        values.append((time.perf_counter() - started) * 1000)
    filtered = []
    for _ in range(TIMED // 4):
        started = time.perf_counter()
        vectored.search("timed", limit=LIMIT, mode="vector", paths=["area7/*"])
        filtered.append((time.perf_counter() - started) * 1000)

    p95 = _percentile(values, 0.95)
    _report(f"vector cold  {cold:6.1f} ms (loads the vectors; not asserted)")
    _report(
        f"vector paths n={len(filtered):3} p50={statistics.median(filtered):6.1f} ms"
        f" p95={_percentile(filtered, 0.95):6.1f} ms max={max(filtered):6.1f} ms (not asserted)"
    )
    _report(
        f"vector       n={len(values):3} p50={statistics.median(values):6.1f} ms"
        f" p95={p95:6.1f} ms max={max(values):6.1f} ms (envelope of hybrid"
        f" {HYBRID_ENVELOPE_MS:.0f} ms, check {VECTOR_SHARE_MS:.0f} ms)"
    )
    assert p95 < VECTOR_SHARE_MS


def test_hybrid_search_over_100000_passages_keeps_the_envelope(vectored: Tower) -> None:
    queries = _queries(random.Random(SEED))  # noqa: S311 - a seeded generator of test data
    for _, query in queries[:WARM_UP]:
        vectored.search(query, limit=LIMIT, mode="hybrid")
    values = []
    for _, query in queries[WARM_UP:]:
        started = time.perf_counter()
        results = vectored.search(query, limit=LIMIT, mode="hybrid")
        values.append((time.perf_counter() - started) * 1000)
        assert len(results) == LIMIT

    p95 = _percentile(values, 0.95)
    _report(
        f"hybrid       n={len(values):3} p50={statistics.median(values):6.1f} ms"
        f" p95={p95:6.1f} ms max={max(values):6.1f} ms (envelope and check"
        f" {HYBRID_ENVELOPE_MS:.0f} ms)"
    )
    assert p95 < HYBRID_ENVELOPE_MS


def _one_shot(root: Path, mode: str) -> float:
    """The median of ``karazhan search`` run as a user runs it, a new process for each query."""
    queries = _queries(random.Random(SEED))[:ONE_SHOT_RUNS]  # noqa: S311 - test data
    command = [sys.executable, "-m", "karazhan", "search", "--tower", str(root), "--mode", mode]
    values, found = [], 0
    for _, query in queries:
        started = time.perf_counter()
        done = subprocess.run(  # noqa: S603
            [*command, "--json", "--", query], capture_output=True, encoding="utf-8", timeout=60
        )
        values.append((time.perf_counter() - started) * 1000)
        assert done.returncode == 0, done.stderr
        document = json.loads(done.stdout)
        assert document["mode"] == mode
        found += len(document["results"])

    assert found
    median = statistics.median(values)
    _report(
        f"one-shot {mode:8} n={len(values):3} p50={median:6.1f} ms max={max(values):6.1f} ms"
        f" (envelope and check {ONE_SHOT_ENVELOPE_MS:.0f} ms)"
    )
    return median


def test_a_one_shot_lexical_search_over_100000_passages_keeps_the_envelope(tower: Tower) -> None:
    assert _one_shot(tower.path.parent.parent, "lexical") < ONE_SHOT_ENVELOPE_MS


@pytest.fixture
def real_model(monkeypatch: pytest.MonkeyPatch) -> Embedder:
    """The default model in the caller's own cache; a test that needs it is skipped without it."""
    if CACHE is None:
        monkeypatch.delenv("KARAZHAN_CACHE")
    else:
        monkeypatch.setenv("KARAZHAN_CACHE", CACHE)
    if why := unavailable(DEFAULT_MODEL):
        pytest.skip(why)
    return EMBEDDERS[DEFAULT_MODEL]()


@pytest.fixture
def real_model_tower(real_model: Embedder, tower: Tower, tmp_path: Path) -> Path:
    """A copy of the tower whose vectors are random and recorded as the real model's, so that the
    command takes them. A copy, as a tower holds one model's vectors and the shared one may hold
    those of the warm tests.
    """
    root = tmp_path / "real"
    layout = fresh_tower(root, "wal")
    tower.export(tmp_path / "copy.db")
    (tmp_path / "copy.db").replace(layout.database)
    with writing(layout, "wal") as connection:
        _moroes.drop_vectors(connection, _moroes.read_fingerprint(connection, layout))
    _embed_at_random(layout, _aran._fingerprint(real_model))
    return root


def test_a_one_shot_hybrid_search_over_100000_passages_keeps_the_envelope(
    real_model_tower: Path,
) -> None:
    assert _one_shot(real_model_tower, "hybrid") < ONE_SHOT_ENVELOPE_MS
