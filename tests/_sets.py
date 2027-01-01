"""Golden files, evaluation sets and fake benchmarks for the tests, and a server on this machine."""

import hashlib
import io
import json
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any
from urllib.parse import urlunsplit

import pytest

from karazhan._benchmarks import BENCHMARKS, Benchmark
from tests._git import write_files
from tools import check_retrieval

BUNDLED = check_retrieval.ROOT / check_retrieval.EVALUATION
needs_bundled_set = pytest.mark.skipif(
    not BUNDLED.is_dir(), reason="the sdist carries no evaluation set"
)

# Three documents that share no word but the ones the questions of QUESTIONS ask for.
CORPUS = {
    "animals.md": "# Animals\n\nThe otter swims in the river.\n",
    "trees.md": "# Trees\n\nThe oak drops its acorns in autumn.\n",
    "tools.txt": "A hammer drives nails into wood.\n",
}


def answer(path: str, **extra: object) -> dict[str, object]:
    return {"path": path, **extra}


def question(
    identifier: str, text: str, *answers: dict[str, object], stratum: str | None = None
) -> dict[str, object]:
    row: dict[str, object] = {"id": identifier, "question": text, "answers": list(answers)}
    if stratum is not None:
        row["stratum"] = stratum
    return row


QUESTIONS = [
    question("river", "otter river", answer("animals.md"), stratum="keyword"),
    question("acorn", "oak acorns", answer("trees.md", lines=[1, 3]), stratum="keyword"),
    question("nail", "what drives a nail", answer("tools.txt"), stratum="natural"),
    question("moon", "lunar eclipse", stratum="none"),
]


def write_golden(path: Path, questions: Sequence[Mapping[str, object]]) -> Path:
    write_files(path.parent, {path.name: "".join(f"{json.dumps(q)}\n" for q in questions)})
    return path


def write_set(
    directory: Path,
    questions: Sequence[Mapping[str, object]] = QUESTIONS,
    corpus: Mapping[str, str | bytes] = CORPUS,
    **manifest: object,
) -> Path:
    """A self-contained evaluation set in ``directory``."""
    about = {"name": "small", "version": "2", "license": "MIT", **manifest}
    write_files(directory, {"set.json": json.dumps(about) + "\n"})
    write_golden(directory / "questions.jsonl", questions)
    (directory / "corpus").mkdir()
    write_files(directory / "corpus", corpus)
    return directory


BEIR_DOCUMENTS = [
    {"_id": "d1", "title": "Otters", "text": "The otter swims in the river."},
    {"_id": "MED-2", "title": "", "text": "The oak drops its acorns in autumn. " * 8},
    {"_id": "d_3", "title": "Hammers", "text": "A hammer drives nails into wood."},
]
BEIR_QUERIES = [
    {"_id": "q1", "text": "otter river"},
    {"_id": "q2", "text": "oak acorns"},
    {"_id": "unjudged", "text": "nobody judged this"},
]
BEIR_QRELS = [("q1", "d1", 2), ("q2", "MED-2", 1), ("q2", "d1", 0)]


def beir_zip(
    name: str = "scifact",
    documents: Sequence[Mapping[str, object]] = BEIR_DOCUMENTS,
    queries: Sequence[Mapping[str, object]] = BEIR_QUERIES,
    qrels: Sequence[tuple[str, str, int]] = BEIR_QRELS,
) -> bytes:
    """A small dataset in the shape of a BEIR zip."""
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as archive:
        for member, rows in (("corpus.jsonl", documents), ("queries.jsonl", queries)):
            archive.writestr("/".join((name, member)), "".join(f"{json.dumps(r)}\n" for r in rows))
        judgements = "".join(f"{q}\t{d}\t{s}\n" for q, d, s in qrels)
        table = f"query-id\tcorpus-id\tscore\n{judgements}"
        archive.writestr("/".join((name, "qrels", "test.tsv")), table)
    return held.getvalue()


@contextmanager
def serving(
    files: Mapping[str, bytes],
    monkeypatch: pytest.MonkeyPatch,
    answers: Mapping[str, tuple[int, str, Mapping[str, str]]] | None = None,
) -> Iterator[str]:
    """Serve ``files`` by name over HTTP on the loopback; yield the base URL, ending in ``/``.

    ``answers`` gives a name a status, its reason phrase and headers instead, such as a redirect.
    """
    monkeypatch.setenv("no_proxy", "*")  # a proxy of the environment must not see the loopback

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if found := (answers or {}).get(self.path.lstrip("/")):
                status, phrase, headers = found
                self.send_response(status, phrase)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                return
            body = files.get(self.path.lstrip("/"))
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield urlunsplit(("http", f"127.0.0.1:{server.server_port}", "/", "", ""))
        finally:
            server.shutdown()
            thread.join()


def fake_benchmark(
    monkeypatch: pytest.MonkeyPatch, url: str, content: bytes, name: str = "scifact"
) -> Benchmark:
    """Point the registered benchmark ``name`` at ``url``, pinned to ``content``."""
    fake = replace(
        BENCHMARKS[name],
        url=f"{url}{name}.zip",
        sha256=hashlib.sha256(content).hexdigest(),
        size=len(content),
    )
    monkeypatch.setitem(BENCHMARKS, name, fake)
    return fake
