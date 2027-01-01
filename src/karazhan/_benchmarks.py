"""Chess Event's sets: a folder that is one, and the public benchmarks an explicit pull fetches."""

import hashlib
import io
import json
import logging
import os
import re
import tempfile
import textwrap
import zipfile
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from karazhan import _aran, _chess, _medivh
from karazhan._chess import EvalReport
from karazhan._download import cache_directory, download, pull_into_place
from karazhan._errors import JSON_SCHEMA_VERSION, KarazhanError, printable, reason
from karazhan._ignore import IgnoreRules
from karazhan._parsers import parser_for
from karazhan._sources import DirectorySource
from karazhan._tower import PathLike, SyncReport, Tower

logger = logging.getLogger(__name__)

SET_FILE = "set.json"
QUESTIONS_FILE = "questions.jsonl"
CORPUS_NAME = "corpus"  # the folder of a set's documents, and the name of the source it becomes
# How an answer's document that a set's corpus lacks is reported: no sync can bring it.
_NOT_IN_CORPUS = f"which {CORPUS_NAME}/ does not hold as an indexed document; check the path"
# A benchmark's document id becomes a file name, so nothing that could name another folder.
DOCUMENT_ID = re.compile(r"[A-Za-z0-9_-]+")
WRAP_COLUMNS = 100
BEIR_URL = "https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets"


@dataclass(frozen=True)
class Benchmark:
    """A public benchmark: where it comes from, what it must hash to and how it becomes a set."""

    name: str
    version: str
    license: str
    homepage: str
    url: str
    sha256: str
    size: int
    convert: Callable[[Path, "Benchmark", Path], None]


def _lines(archive: zipfile.ZipFile, member: str) -> list[str]:
    """The lines of one member that are not blank, read by name: nothing is extracted.

    A list: a generator left half-read by an error would hold the archive open, and Windows does
    not delete an open file.
    """
    with archive.open(member) as raw, io.TextIOWrapper(raw, encoding="utf-8", newline="\n") as text:
        return [line.rstrip("\r\n") for line in text if line.strip()]


def _rows(archive: zipfile.ZipFile, member: str) -> Iterator[tuple[str, str, str]]:
    """The ``_id``, ``title`` and ``text`` of each line of a BEIR JSON Lines member."""
    for line in _lines(archive, member):
        row = json.loads(line)
        if not isinstance(row, dict):
            raise ValueError(f"a line of {member} is not an object")
        identifier, title, text = row.get("_id"), row.get("title", ""), row.get("text")
        if not (isinstance(identifier, str) and isinstance(title, str) and isinstance(text, str)):
            raise ValueError(f"a line of {member} has no '_id' or 'text' string")
        yield identifier, title, text


def _write_documents(archive: zipfile.ZipFile, member: str, corpus: Path) -> set[str]:
    """Each document as ``ID.md``: its title as a heading, then its text wrapped; return the ids."""
    documents = set()
    for identifier, title, text in _rows(archive, member):
        if not DOCUMENT_ID.fullmatch(identifier):
            raise ValueError(f"the document id {identifier!r} cannot be a file name")
        if identifier in documents:
            raise ValueError(f"the document id {identifier!r} is used twice")
        body = textwrap.fill(
            text, width=WRAP_COLUMNS, break_long_words=False, break_on_hyphens=False
        )
        title = " ".join(title.split())
        if title:
            body = f"# {title}\n\n{body}"
        # "x": two ids that differ in case must not become one file where case is folded.
        with open(corpus / f"{identifier}.md", "xb") as file:
            file.write(f"{body}\n".encode())
        documents.add(identifier)
    return documents


def _judgements(
    archive: zipfile.ZipFile, member: str, documents: set[str]
) -> dict[str, dict[str, int]]:
    """Each query's documents with a positive judgement, and their scores."""
    found: dict[str, dict[str, int]] = {}
    for line in _lines(archive, member)[1:]:  # after the header
        query, document, score = line.split("\t")
        if int(score) > 0:
            if document not in documents:
                raise ValueError(f"{member} judges {document!r}, which the corpus does not hold")
            found.setdefault(query, {})[document] = int(score)
    return found


def _convert_beir(archive: Path, benchmark: Benchmark, destination: Path) -> None:
    """Build an evaluation set from a BEIR zip: its corpus and the queries the test split judges."""
    name = benchmark.name
    corpus = destination / CORPUS_NAME
    corpus.mkdir(parents=True)
    try:
        with zipfile.ZipFile(archive) as zipped:
            documents = _write_documents(zipped, f"{name}/corpus.jsonl", corpus)
            judged = _judgements(zipped, f"{name}/qrels/test.tsv", documents)
            questions = [
                {
                    "id": identifier,
                    "question": text,
                    "stratum": _chess.DEFAULT_STRATUM,
                    "answers": [
                        {"path": f"{document}.md", "grade": grade}
                        for document, grade in judged[identifier].items()
                    ],
                }
                for identifier, _title, text in _rows(zipped, f"{name}/queries.jsonl")
                if identifier in judged
            ]
        if not questions or len(questions) != len(judged):
            raise ValueError("the test judgements and the queries do not match")
    # RuntimeError: an encrypted member, or a compression method zipfile does not have.
    except (KeyError, ValueError, RuntimeError, zipfile.BadZipFile, zlib.error) as error:
        raise KarazhanError(f"the {name} archive is not the BEIR dataset expected: {error}") from (
            error
        )
    # As bytes, so that the set and its digest are the same on every platform.
    manifest = {"name": name, "version": benchmark.version, "license": benchmark.license}
    (destination / SET_FILE).write_bytes(f"{json.dumps(manifest)}\n".encode())
    lines = "".join(f"{json.dumps(question)}\n" for question in questions)
    (destination / QUESTIONS_FILE).write_bytes(lines.encode())


BENCHMARKS: dict[str, Benchmark] = {
    benchmark.name: benchmark
    for benchmark in (
        Benchmark(
            name="scifact",
            version="1",
            license="claims CC BY 4.0, abstracts ODC-By 1.0",
            homepage="https://github.com/allenai/scifact",
            url=f"{BEIR_URL}/scifact.zip",
            sha256="536e14446a0ba56ed1398ab1055f39fe852686ecad24a6306c80c490fa8e0165",
            size=2_816_079,
            convert=_convert_beir,
        ),
        Benchmark(
            name="nfcorpus",
            version="1",
            license="see its home page for the terms",
            homepage="https://www.cl.uni-heidelberg.de/statnlpgroup/nfcorpus/",
            url=f"{BEIR_URL}/nfcorpus.zip",
            sha256="efe5be03f8c5b86a5870102d0599d227c8c6e2484328e68c6522560385671b0b",
            size=2_448_432,
            convert=_convert_beir,
        ),
    )
}


def benchmark_directory(benchmark: Benchmark) -> Path:
    """Where the benchmark is kept once pulled."""
    return cache_directory() / "benchmarks" / f"{benchmark.name}-{benchmark.version}"


def is_pulled(directory: Path) -> bool:
    """Whether a pulled benchmark is whole; a pull moves it into place only when it is."""
    return (
        os.path.isfile(directory / SET_FILE)
        and os.path.isfile(directory / QUESTIONS_FILE)
        and os.path.isdir(directory / CORPUS_NAME)
    )


def pull_benchmark(name: str) -> Path:
    """Download the public benchmark ``name`` and make an evaluation set of it; return its folder.

    This is the one call of the evaluation that uses the network. A benchmark already there is not
    downloaded again. It is built beside its place and moved there at the end, so an interrupted
    pull leaves nothing that looks whole.
    """
    benchmark = BENCHMARKS.get(name)
    if benchmark is None:
        known = ", ".join(BENCHMARKS)
        raise KarazhanError(f"no benchmark named {name!r}; the benchmarks are {known}")

    def build(scratch: Path) -> Path:
        archive, built = scratch / "archive.zip", scratch / "set"
        # Warnings, so that a caller sees them without setting up logging: what is about to be
        # fetched is others' data, under its own terms.
        logger.warning("%s licence: %s (%s)", name, benchmark.license, benchmark.homepage)
        logger.warning("downloading %s", benchmark.url)
        download(benchmark.url, benchmark.sha256, benchmark.size, archive)
        benchmark.convert(archive, benchmark, built)
        return built

    return pull_into_place(benchmark_directory(benchmark), is_pulled, "benchmark", build)


def pulled_to_dict(benchmark: Benchmark, path: Path, downloaded: bool) -> dict[str, object]:
    """The ``--json`` document of ``eval pull``."""
    return {
        "schema_version": JSON_SCHEMA_VERSION,
        "name": benchmark.name,
        "version": benchmark.version,
        "license": benchmark.license,
        "homepage": benchmark.homepage,
        "path": str(path),
        "downloaded": downloaded,
    }


def _find_set(where: str) -> Path:
    """The folder of the set ``where`` names: a folder, or a pulled benchmark."""
    directory = Path(where)
    has_set_file = os.path.isfile(directory / SET_FILE)
    # A bare name is a benchmark unless a folder of that name is a set.
    if has_set_file or "/" in where or os.sep in where:
        if not has_set_file:
            raise KarazhanError(
                f"{printable(where)} is not an evaluation set: it has no {SET_FILE}"
            )
        return directory
    benchmark = BENCHMARKS.get(where)
    if benchmark is None:
        raise KarazhanError(
            f"no evaluation set {where!r}: give a folder that holds {SET_FILE}, or a benchmark"
            f" ({', '.join(BENCHMARKS)})"
        )
    pulled = benchmark_directory(benchmark)
    if not is_pulled(pulled):
        raise KarazhanError(
            f'the benchmark {where} is not here yet; run "karazhan eval pull {where}"'
        )
    return pulled


def _read_manifest(path: Path) -> tuple[str, str]:
    """The name and the version a ``set.json`` gives, after checking it holds what it must."""
    data = _chess.read_bytes(path)
    keys = ("name", "version", "license")
    try:
        document = _chess.as_object(json.loads(data.decode("utf-8-sig")), SET_FILE, keys)
        name, version, _license = (_chess.as_string(document[key], repr(key)) for key in keys)
    except (ValueError, RecursionError) as error:
        raise KarazhanError(f"{printable(str(path))}: {error}") from error
    return name, version


def set_digest(directory: Path) -> str:
    """The SHA-256 of a set: ``set.json``, the questions and the documents below ``corpus/``.

    The documents are the files the corpus source offers and a parser reads, so a stray
    ``.DS_Store`` or ``Thumbs.db`` does not change it.
    """
    digest = hashlib.sha256()
    try:
        scan = DirectorySource(directory / CORPUS_NAME, {}).scan(IgnoreRules())
        names = [SET_FILE, QUESTIONS_FILE]
        names += [f"{CORPUS_NAME}/{file.path}" for file in scan.files if parser_for(file.path)]
        for name in sorted(names):
            content = hashlib.sha256((directory / name).read_bytes()).hexdigest()
            digest.update(f"{name}\0{content}\n".encode())
    except OSError as error:
        raise KarazhanError(
            f"cannot read the set {printable(str(directory))}: {reason(error)}"
        ) from error
    return digest.hexdigest()


def _require_complete(report: SyncReport, corpus: Path) -> None:
    """A corpus that was read in part would score wrong.

    A file no parser reads is no part of it, but one that the ignore rules leave out is.
    """
    # The corpus may be the top of a git work tree: its .git folder is no document of the set.
    # A link to a folder is not followed and not counted as ignored.
    git = corpus / ".git"
    ignored = sum(source.ignored for source in report.sources)
    ignored -= int(os.path.isdir(git) and not os.path.islink(git))
    if ignored:
        raise KarazhanError(
            f"cannot score the set: the ignore rules leave out {ignored} of the files and folders"
            f" of {CORPUS_NAME}/; move them out of it, or remove the rule that names them"
        )
    skipped = [file for source in report.sources for file in source.skipped]
    if not skipped:
        return
    first = skipped[0]
    where = f"{CORPUS_NAME}/{first.path}" if first.path else CORPUS_NAME
    more = f" (and {len(skipped) - 1} more)" if len(skipped) > 1 else ""
    raise KarazhanError(
        f"cannot score the set: {printable(where)}{more} could not be indexed: {first.detail}"
    )


def evaluate_set(where: PathLike, *, mode: str = _medivh.AUTO) -> EvalReport:
    """Score search on a self-contained evaluation set.

    ``mode`` is the way of searching, as for ``Tower.search``, and the report says which one ran.
    A lexical evaluation embeds nothing. A hybrid or vector one embeds the corpus and the
    questions with the model ``KARAZHAN_EMBEDDING_MODEL`` names, else the default one, which must
    be pulled; the ``config.toml`` of no tower counts. ``auto`` embeds when a sync would, and is
    hybrid then, else lexical. Embedding a public benchmark takes minutes. The reranker
    ``KARAZHAN_RERANKER`` names, if any, reorders the passages of every mode.

    ``where`` is a folder that holds ``set.json``, ``questions.jsonl`` and ``corpus/``, or the name
    of a pulled benchmark. The corpus is indexed into a tower of its own in a temporary folder,
    which is removed afterwards; the set is only read.
    """
    return score_set(where, mode)


def score_set(
    where: PathLike, mode: str, model: str | None = None, reranker: str | None = None
) -> EvalReport:
    """``evaluate_set``, with ``model`` instead of the configured embedding model and ``reranker``
    instead of the configured reranker when given.

    For the offline retrieval gate, which scores hybrid and vector search with the hashing
    embedder, and every mode with no reranker.
    """
    _medivh.require_mode(mode)
    directory = _find_set(os.fspath(where))
    name, version = _read_manifest(directory / SET_FILE)
    golden = _chess.load_golden(directory / QUESTIONS_FILE)
    if not os.path.isdir(directory / CORPUS_NAME):
        raise KarazhanError(f"{printable(str(directory))} has no {CORPUS_NAME} folder")
    digest = set_digest(directory)
    with (
        tempfile.TemporaryDirectory(prefix="karazhan-eval-", ignore_cleanup_errors=True) as scratch,
        Tower.create(scratch) as tower,
    ):
        if mode == _medivh.LEXICAL:  # it uses no vector, whatever the environment says of a model
            model = _aran.NONE
        else:
            model = model or tower._config.embedding_model
            if mode != _medivh.AUTO:
                _aran.require_embedder(model)  # before the corpus is indexed for nothing
            else:
                try:
                    if embedder := _aran.embedder_for(model):
                        _aran.embed_query(embedder, _aran.PROBE)
                except KarazhanError as error:  # the sync would refuse it, auto does without
                    logger.warning("searched by words only: %s", error)
                    model = _aran.NONE
        tower._config = replace(
            tower._config, embedding_model=model, reranker=reranker or tower._config.reranker
        )
        # Not auto: a corpus that is the top of a git work tree is still read as a folder.
        tower.add_source(directory / CORPUS_NAME, name=CORPUS_NAME, kind=DirectorySource.kind)
        _require_complete(tower.sync(), directory / CORPUS_NAME)
        return tower._evaluate(
            golden.questions,
            name=name,
            version=version,
            digest=digest,
            absent=_NOT_IN_CORPUS,
            mode=mode,
        )
