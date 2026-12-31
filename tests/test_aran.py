"""Shade of Aran: what is embedded, the vectors a sync stores, and when it embeds again."""

import json
import logging
import shutil
import sqlite3  # noqa: TID251 - reads the vectors the API does not return, and plants a damaged one
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

import karazhan
from karazhan import EmbeddingReport, KarazhanError, Tower, _aran, _curator, evaluate_set
from karazhan._cli import main
from karazhan._embedders import (
    DEFAULT_MODEL,
    EMBEDDERS,
    GRAPH_FILE,
    NEEDS_EXTRA,
    Embedded,
    HashingEmbedder,
)
from karazhan._parsers.markdown import MarkdownParser
from karazhan._tower import EMBEDDING_MODEL_ENV
from tests._git import write_files
from tests._models import WIDTH, fake_model, model_files, put_model
from tests._sets import write_set
from tests._towers import old_tower

HASHING = HashingEmbedder.name
NOT_PULLED = f'the model {DEFAULT_MODEL} is not here yet; run "karazhan model pull"'
SECTIONS = "## Alpha\n\nalpha text\n\n## Beta\n\nbeta text\n"
PAGE = "<html><head>{title}</head><body><h2>One</h2><p>one</p><h2>Two</h2><p>two</p></body></html>"


class Spy(HashingEmbedder):
    """The hashing embedder that keeps the batches it is given, and can be told to fail."""

    def __init__(self) -> None:
        self.batches: list[list[str]] = []
        self.fail_after: int | None = None  # the batches it takes before it fails
        self.version = 1  # of its fingerprint: another one is another model
        self.meanwhile: Callable[[], None] = lambda: None

    def fingerprint(self) -> dict[str, object]:
        return {**super().fingerprint(), "version": self.version}

    def embed_documents(self, texts: Sequence[str]) -> Embedded:
        if self.fail_after is not None and len(self.batches) >= self.fail_after:
            raise RuntimeError("the model\n  broke")
        self.meanwhile()
        self.batches.append(list(texts))
        return super().embed_documents(texts)

    def taken(self) -> list[str]:
        """The texts it was given since the last call."""
        texts = [text for batch in self.batches for text in batch]
        self.batches.clear()
        return texts


@pytest.fixture(autouse=True)
def journal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> Spy:
    """The configured embedder: hashing, watched."""
    embedder = Spy()
    monkeypatch.setitem(EMBEDDERS, HASHING, lambda: embedder)
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, HASHING)
    return embedder


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    directory = tmp_path / "docs"
    directory.mkdir()
    return directory


@pytest.fixture
def tower(tmp_path: Path, docs: Path, request: pytest.FixtureRequest) -> Iterator[Tower]:
    """An open tower with the empty source ``docs``."""
    if "spy" in request.fixturenames:
        request.getfixturevalue("spy")  # a tower reads its configuration as it opens
    with Tower.create(tmp_path / "tower") as opened:
        opened.add_source(docs, name="docs")
    with Tower.open(tmp_path / "tower") as opened:
        yield opened


def reopened(tower: Tower) -> Tower:
    """The same tower with the configuration as it is now."""
    return Tower.open(tower.path.parent.parent)


def rows(tower: Tower, sql: str, *values: object) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(tower.path)) as raw:
        return raw.execute(sql, values).fetchall()


def change(tower: Tower, sql: str, *values: object) -> None:
    with closing(sqlite3.connect(tower.path)) as raw, raw:
        raw.execute(sql, values)


def vectors(tower: Tower) -> dict[tuple[object, object], object]:
    """Each passage's vector (None when it has none), by its document's path and its text."""
    found = rows(
        tower,
        "SELECT d.path, p.text, v.vector FROM passages p JOIN documents d ON d.id = p.document_id"
        " LEFT JOIN vectors v ON v.passage_id = p.id",
    )
    return {(path, text): vector for path, text, vector in found}


def vector_of(text: str) -> bytes:
    return HashingEmbedder().embed_documents([text]).vectors[0]


def assert_every_vector_has_its_passage(tower: Tower) -> None:
    orphans = "SELECT count(*) FROM vectors WHERE passage_id NOT IN (SELECT id FROM passages)"
    assert rows(tower, orphans) == [(0,)]
    assert rows(tower, "PRAGMA foreign_key_check") == []


def uninterrupted(tmp_path: Path, docs: Path) -> dict[tuple[object, object], object]:
    """The vectors of a tower that syncs ``docs`` in one run."""
    with Tower.create(tmp_path / "whole") as whole:
        whole.add_source(docs, name="docs")
        whole.sync()
        return vectors(whole)


def write_numbered(docs: Path, count: int) -> None:
    """``count`` documents of one passage each."""
    write_files(docs, {f"doc{number:03d}.txt": f"note {number}\n" for number in range(count)})


# What is embedded.


def test_a_passage_is_embedded_with_its_title_its_headings_and_its_text() -> None:
    text = _aran.passage_text("Guide", "a.md", ["Install", "Linux"], "run it")

    assert text == "Guide\nInstall > Linux\nrun it"


@pytest.mark.parametrize(
    ("title", "path", "headings", "text"),
    [
        ("Guide", "a.md", ["Guide", "Linux"], "Guide > Linux\nrun it"),  # the headings say it
        ("a", "sub/a.md", [], "run it"),  # the file name is the title of a document without one
        ("a.py", "sub/a.py", ["main"], "main\nrun it"),  # and with its suffix in Python
        ("", "a.md", [], "run it"),
        ("Guide", "a.md", [], "Guide\nrun it"),
    ],
)
def test_a_title_that_adds_nothing_is_left_out(
    title: str, path: str, headings: list[str], text: str
) -> None:
    assert _aran.passage_text(title, path, headings, "run it") == text


def test_a_sync_embeds_every_passage_once(tower: Tower, docs: Path, spy: Spy) -> None:
    write_files(docs, {"a.md": f"---\ntitle: Guide\n---\n\n{SECTIONS}"})

    report = tower.sync().embedding

    texts = spy.taken()
    assert texts[1:] == [
        "Guide\nAlpha\n## Alpha\n\nalpha text",
        "Guide\nBeta\n## Beta\n\nbeta text",
    ]
    assert [row[0] for row in rows(tower, "SELECT vector FROM vectors ORDER BY passage_id")] == [
        vector_of(text) for text in texts
    ]
    assert report == EmbeddingReport(HASHING, 3, 0, 3)
    assert report.to_dict() == {"model": HASHING, "embedded": 3, "truncated": 0, "vectors": 3}
    status = tower.status()
    assert (status.vectors, status.truncated_vectors, status.stale_vectors) == (3, 0, 0)
    assert status.fingerprint["embedding"] == {
        "name": HASHING,
        "version": 1,
        "dimensions": HashingEmbedder.dimensions,
        "template": _aran.TEMPLATE_VERSION,
    }

    assert tower.sync().embedding == EmbeddingReport(HASHING, 0, 0, 3)
    assert spy.taken() == []


def test_a_sync_of_one_source_embeds_what_every_source_lacks(
    tower: Tower, docs: Path, tmp_path: Path, spy: Spy, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(docs, {"a.txt": "first\n"})
    write_files(tmp_path / "more", {"b.txt": "second\n"})
    tower.add_source(tmp_path / "more", name="more")
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, _aran.NONE)
    with reopened(tower) as without:
        assert without.sync().embedding is None
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, HASHING)

    with reopened(tower) as with_model:
        report = with_model.sync(["docs"]).embedding

    assert report == EmbeddingReport(HASHING, 2, 0, 2)
    assert spy.taken() == ["first", "second"]


# What is not embedded again (ROADMAP.md, *Design envelope*).


@pytest.mark.parametrize(
    ("name", "renamed", "content"),
    [
        ("a.md", "b.md", "# Guide\n\nbody\n"),
        ("a.md", "sub/b.md", "no heading at all\n"),  # the title is the file name, and changes
        ("a.txt", "b.txt", "plain\n"),
        ("a.py", "b.py", "# a comment on its own line\n"),
        ("faq.md", "help.md", f"---\ntitle: faq\n---\n\n{SECTIONS}"),  # named after its file
    ],
)
def test_a_renamed_file_is_not_embedded_again(
    tower: Tower, docs: Path, spy: Spy, name: str, renamed: str, content: str
) -> None:
    write_files(docs, {name: content})
    tower.sync()
    before = sorted(rows(tower, "SELECT passage_id, vector FROM vectors"))
    assert spy.taken()
    (docs / renamed).parent.mkdir(exist_ok=True)
    (docs / name).rename(docs / renamed)

    [source] = tower.sync().sources

    assert (source.renamed, source.added, source.removed) == (1, 0, 0)
    assert spy.taken() == []
    assert sorted(rows(tower, "SELECT passage_id, vector FROM vectors")) == before


def test_only_the_changed_passage_of_an_edited_file_is_embedded(
    tower: Tower, docs: Path, spy: Spy
) -> None:
    write_files(docs, {"a.md": SECTIONS})
    tower.sync()
    spy.taken()
    write_files(docs, {"a.md": SECTIONS.replace("alpha text", "other text")})

    tower.sync()

    assert spy.taken() == ["Alpha\n## Alpha\n\nother text"]
    assert tower.status().vectors == 2
    assert_every_vector_has_its_passage(tower)


def test_a_document_parsed_again_keeps_the_vectors_of_its_unchanged_passages(
    tower: Tower, docs: Path, spy: Spy, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(docs, {"a.md": SECTIONS})
    tower.sync()
    spy.taken()
    monkeypatch.setattr(MarkdownParser, "version", MarkdownParser.version + 1)

    [source] = tower.sync().sources

    assert source.changed == 1
    assert spy.taken() == []
    assert tower.status().vectors == 2


@pytest.mark.parametrize(
    ("before", "after"),
    [("", "<title>Guide</title>"), ("<title>Guide</title>", "<title>Manual</title>")],
    ids=["from-none", "to-another"],
)
def test_a_changed_title_embeds_the_passages_again(
    tower: Tower, docs: Path, spy: Spy, before: str, after: str
) -> None:
    write_files(docs, {"page.html": PAGE.format(title=before)})
    tower.sync()
    ids = rows(tower, "SELECT id FROM passages ORDER BY id")
    spy.taken()
    write_files(docs, {"page.html": PAGE.format(title=after)})

    tower.sync()

    title = after.removeprefix("<title>").removesuffix("</title>")
    assert rows(tower, "SELECT id FROM passages ORDER BY id") == ids  # the passages are the same
    assert spy.taken() == [f"{title}\nOne\nOne\n\none", f"{title}\nTwo\nTwo\n\ntwo"]
    assert tower.status().vectors == 2


def test_a_reused_passage_row_never_keeps_the_old_vector(
    tower: Tower, docs: Path, spy: Spy
) -> None:
    write_files(docs, {"a.txt": "the first text\n"})
    tower.sync()
    [(first, _)] = rows(tower, "SELECT passage_id, vector FROM vectors")
    (docs / "a.txt").unlink()
    tower.sync()
    write_files(docs, {"b.txt": "quite another text\n"})

    tower.sync()

    assert rows(tower, "SELECT passage_id, vector FROM vectors") == [
        (first, vector_of("quite another text"))
    ]


# Batches and interruptions.


def test_passages_are_embedded_32_at_a_time_in_the_order_of_their_ids(
    tower: Tower, docs: Path, spy: Spy, caplog: pytest.LogCaptureFixture
) -> None:
    write_numbered(docs, 70)

    with caplog.at_level(logging.INFO, logger=_curator.progress.name):
        tower.sync()

    assert [len(batch) for batch in spy.batches] == [32, 32, 6]
    assert spy.taken() == [f"note {number}" for number in range(70)]
    assert [line for line in caplog.messages if line.startswith("embedding")] == [
        "embedding: 32/70",
        "embedding: 64/70",
        "embedding: 70/70",
    ]


def test_no_read_is_held_open_while_a_batch_is_embedded(
    tower: Tower, docs: Path, spy: Spy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "wal")
    monkeypatch.setattr(_aran, "BATCH_SIZE", 2)
    write_numbered(docs, 6)
    busy: list[object] = []

    def checkpoint() -> None:
        # It cannot empty the log while any reader is on it.
        with closing(sqlite3.connect(tower.path, timeout=0)) as raw:
            busy.append(raw.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0])

    spy.meanwhile = checkpoint

    with reopened(tower) as logging_ahead:
        logging_ahead.sync()

    assert busy == [0, 0, 0]


@pytest.mark.parametrize("mode", ["delete", "wal"])
def test_an_interrupted_sync_keeps_its_batches_and_the_next_one_resumes(
    tower: Tower,
    docs: Path,
    tmp_path: Path,
    spy: Spy,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", mode)
    monkeypatch.setattr(_aran, "BATCH_SIZE", 2)
    write_numbered(docs, 7)
    spy.fail_after = 2

    with reopened(tower) as broken:
        with pytest.raises(KarazhanError) as error:
            broken.sync()

        assert str(error.value) == f"cannot embed with {HASHING}: the model broke"
        status = broken.status()
        assert (status.documents, status.vectors, status.stale_vectors) == (7, 4, 0)
        assert broken.doctor().ok
    spy.fail_after = None
    spy.taken()

    with reopened(tower) as resumed:
        report = resumed.sync().embedding

    assert report == EmbeddingReport(HASHING, 3, 0, 7)
    assert spy.taken() == ["note 4", "note 5", "note 6"]
    assert vectors(tower) == uninterrupted(tmp_path, docs)


def test_a_first_batch_that_fails_records_no_fingerprint(
    tower: Tower, docs: Path, spy: Spy
) -> None:
    write_numbered(docs, 1)
    spy.fail_after = 0

    with pytest.raises(KarazhanError, match="cannot embed with hashing"):
        tower.sync()

    status = tower.status()
    assert (status.documents, status.vectors) == (1, 0)
    assert status.fingerprint["embedding"] is None


def test_an_interrupted_reembed_is_resumed_by_a_plain_sync(
    tower: Tower, docs: Path, tmp_path: Path, spy: Spy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_aran, "BATCH_SIZE", 2)
    write_numbered(docs, 7)
    tower.sync()
    spy.taken()
    spy.version, spy.fail_after = 2, 1

    with pytest.raises(KarazhanError, match="cannot embed"):
        tower.sync(reembed=True)

    status = tower.status()
    assert (status.vectors, status.stale_vectors) == (2, 0)  # none of the old model's is left
    spy.fail_after = None
    spy.taken()

    assert tower.sync().embedding == EmbeddingReport(HASHING, 5, 0, 7)
    assert spy.taken() == [f"note {number}" for number in range(2, 7)]
    assert vectors(tower) == uninterrupted(tmp_path, docs)


# Another model, or none.


@pytest.mark.parametrize("what", ["model", "template"])
def test_vectors_of_another_model_or_template_are_left_until_reembed(
    tower: Tower,
    docs: Path,
    spy: Spy,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    what: str,
) -> None:
    write_files(docs, {"a.md": SECTIONS})
    tower.sync()
    old = vectors(tower)
    spy.taken()
    if what == "model":
        spy.version = 2
    else:
        monkeypatch.setattr(_aran, "TEMPLATE_VERSION", 2)
    write_files(docs, {"a.md": SECTIONS.replace("alpha text", "other text")})

    report = tower.sync().embedding

    assert report == EmbeddingReport(HASHING, 0, 0, 1)
    assert spy.taken() == []
    assert caplog.messages == [_aran.STALE_VECTORS]
    [(changed, missing), (kept, vector)] = sorted(vectors(tower).items(), key=str)
    assert (missing, vector) == (None, old[kept])
    assert changed not in old
    assert tower.status().stale_vectors == 1

    assert tower.sync(reembed=True).embedding == EmbeddingReport(HASHING, 2, 0, 2)

    assert len(spy.taken()) == 2
    status = tower.status()
    assert status.stale_vectors == 0
    embedding = status.fingerprint["embedding"]
    assert isinstance(embedding, dict)
    assert (embedding["version"], embedding["template"]) == (spy.version, _aran.TEMPLATE_VERSION)


@pytest.mark.parametrize("model", [_aran.NONE, _aran.AUTO])
def test_with_nothing_to_embed_with_the_vectors_stay(
    tower: Tower,
    docs: Path,
    spy: Spy,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    model: str,
) -> None:
    write_files(docs, {"a.md": SECTIONS})
    tower.sync()
    old = vectors(tower)
    spy.taken()
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, model)
    write_files(docs, {"a.md": SECTIONS.replace("alpha text", "other text")})

    with reopened(tower) as without:
        assert without.sync().embedding is None

        # Stale is what the configured model did not make; "none" configures no model.
        assert without.status().stale_vectors == (0 if model == _aran.NONE else 1)

    assert spy.taken() == []
    assert caplog.messages == []
    left = vectors(tower)
    assert sorted(left.values(), key=str) == sorted(
        [None, old["a.md", "## Beta\n\nbeta text"]], key=str
    )


@pytest.mark.parametrize(
    ("model", "without_extra", "reembed", "message"),
    [
        (DEFAULT_MODEL, False, False, NOT_PULLED),
        (DEFAULT_MODEL, True, False, NEEDS_EXTRA),
        (_aran.AUTO, False, True, NOT_PULLED),
        (_aran.AUTO, True, True, NEEDS_EXTRA),
        (_aran.NONE, False, True, _aran.NOTHING_EMBEDS),
    ],
)
def test_a_setup_that_cannot_embed_fails_before_anything_is_written(
    tower: Tower,
    docs: Path,
    spy: Spy,
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    without_extra: bool,
    reembed: bool,
    message: str,
) -> None:
    write_files(docs, {"a.txt": "kept\n"})
    tower.sync()
    before = vectors(tower)
    write_files(docs, {"b.txt": "not read\n"})
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, model)
    if without_extra:
        monkeypatch.setitem(sys.modules, "onnxruntime", None)

    with reopened(tower) as wrong:
        with pytest.raises(KarazhanError) as error:
            wrong.sync(reembed=reembed)

        assert str(error.value) == message
    assert vectors(tower) == before


def test_a_dry_run_embeds_nothing_and_takes_no_reembed(tower: Tower, docs: Path, spy: Spy) -> None:
    write_files(docs, {"a.txt": "text\n"})

    assert tower.sync(dry_run=True).embedding is None
    with pytest.raises(ValueError, match="reembed or dry_run"):
        tower.sync(dry_run=True, reembed=True)

    assert spy.taken() == []
    assert tower.status().vectors == 0


def test_an_evaluation_set_is_scored_without_embedding(
    tmp_path: Path, spy: Spy, monkeypatch: pytest.MonkeyPatch
) -> None:
    where = write_set(tmp_path / "set")

    evaluate_set(where)

    assert spy.taken() == []
    monkeypatch.setenv(EMBEDDING_MODEL_ENV, DEFAULT_MODEL)  # not pulled: it does not matter
    assert evaluate_set(where).fingerprint["embedding"] is None


# The pinned model, as the tiny one of the tests.


def test_auto_embeds_with_the_default_model_once_it_is_pulled(
    tower: Tower, docs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(docs, {"a.md": SECTIONS})
    assert tower.sync().embedding is None
    files = model_files()
    put_model(fake_model(monkeypatch, files), files)

    report = tower.sync().embedding

    assert report == EmbeddingReport(DEFAULT_MODEL, 2, 0, 2)
    assert rows(tower, "SELECT DISTINCT length(vector) FROM vectors") == [(4 * WIDTH,)]
    assert tower.status().stale_vectors == 0
    assert tower.doctor().ok


@pytest.mark.parametrize(
    ("files_", "message"),
    [
        (
            {"a.txt": "a text that is longer than the eight tokens of this model\n"},
            "1 passage is longer than the 8 tokens {} reads; only its start is in its vector",
        ),
        (
            {
                "a.txt": "a text that is longer than the eight tokens of this model\n",
                "b.txt": "another one that runs well past what the model reads\n",
                "c.txt": "a\n",
            },
            "2 passages are longer than the 8 tokens {} reads; only their start is in their vector",
        ),
    ],
    ids=["one", "two"],
)
def test_a_passage_over_the_input_limit_is_counted_stored_and_warned_of(
    tower: Tower,
    docs: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    files_: dict[str, str],
    message: str,
) -> None:
    write_files(docs, dict(files_))
    files = model_files()
    put_model(fake_model(monkeypatch, files, max_tokens=8), files)
    cut = len([text for text in files_.values() if len(text) > 8])

    report = tower.sync().embedding

    assert report is not None
    assert (report.embedded, report.truncated) == (len(files_), cut)
    assert rows(tower, "SELECT sum(truncated) FROM vectors") == [(cut,)]
    assert tower.status().truncated_vectors == cut
    assert caplog.messages == [message.format(DEFAULT_MODEL)]


def test_a_damaged_model_fails_after_the_documents_are_synced(
    tower: Tower, docs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(docs, {"a.txt": "text\n"})
    files = model_files()
    directory = put_model(fake_model(monkeypatch, files), files)
    (directory / GRAPH_FILE).write_bytes(b"not a graph")

    with pytest.raises(KarazhanError, match=f"cannot load the model {DEFAULT_MODEL}: "):
        tower.sync()

    status = tower.status()
    assert (status.documents, status.passages, status.vectors) == (1, 1, 0)


# Vectors go where their passages go.


def two_documents(tower: Tower, docs: Path) -> None:
    write_files(docs, {"a.txt": "first secret\n", "b.txt": "second\n"})
    tower.sync()


@pytest.mark.parametrize(
    ("remove", "left"),
    [
        (lambda tower: tower.purge(source="docs"), 0),
        (lambda tower: tower.purge(path="a.*"), 1),
        (lambda tower: tower.purge(text="secret"), 1),
        (lambda tower: tower.remove_source("docs"), 0),
        (lambda tower: tower.reindex(), 2),
    ],
    ids=["purge-source", "purge-path", "purge-text", "source-remove", "reindex"],
)
def test_no_vector_outlives_its_passage(
    tower: Tower, docs: Path, spy: Spy, remove: Callable[[Tower], object], left: int
) -> None:
    two_documents(tower, docs)

    remove(tower)

    assert rows(tower, "SELECT count(*) FROM passages") == [(left,)]
    assert rows(tower, "SELECT count(*) FROM vectors") == [(left,)]
    assert_every_vector_has_its_passage(tower)


def test_a_migration_keeps_the_vectors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = old_tower(tmp_path, monkeypatch)
    sql = "SELECT passage_id, truncated, vector FROM vectors"
    with closing(sqlite3.connect(layout.database)) as raw:
        before = raw.execute(sql).fetchall()

    with Tower.open(tmp_path) as tower:
        tower.migrate()

        assert len(before) == 1
        assert rows(tower, sql) == before


def test_an_export_carries_the_vectors_and_another_setup_is_told_they_are_stale(
    tower: Tower,
    docs: Path,
    tmp_path: Path,
    spy: Spy,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    two_documents(tower, docs)
    tower.export(tmp_path / "copy.db")
    with Tower.create(tmp_path / "elsewhere") as other:
        database = other.path
    shutil.copyfile(tmp_path / "copy.db", database)
    monkeypatch.delenv(EMBEDDING_MODEL_ENV)
    files = model_files()
    put_model(fake_model(monkeypatch, files), files)
    write_files(docs, {"c.txt": "third\n"})

    with Tower.open(tmp_path / "elsewhere") as other:
        assert (other.status().vectors, other.status().stale_vectors) == (2, 2)

        report = other.sync().embedding

        assert report == EmbeddingReport(DEFAULT_MODEL, 0, 0, 2)
        assert caplog.messages == [_aran.STALE_VECTORS]
        assert rows(other, "SELECT count(*), max(length(vector)) FROM vectors") == [
            (2, 4 * HashingEmbedder.dimensions)
        ]


# Doctor.


def check_vectors(tower: Tower) -> tuple[str, str]:
    [check] = [check for check in tower.doctor().checks if check.name == "vectors"]
    return check.status, check.detail


def test_doctor_checks_the_length_of_every_vector(tower: Tower, docs: Path, spy: Spy) -> None:
    assert check_vectors(tower) == ("skip", "the tower has no vectors")
    two_documents(tower, docs)
    size = HashingEmbedder.dimensions
    assert check_vectors(tower) == ("ok", f"every vector has {size} dimensions")
    change(tower, "UPDATE vectors SET vector = x'00000000' WHERE rowid = 1")

    detail = f"1 of 2 vectors do not have {size} dimensions"
    assert check_vectors(tower) == ("fail", f'{detail}; run "karazhan sync --reembed"')

    tower.sync(reembed=True)
    assert check_vectors(tower)[0] == "ok"


@pytest.mark.parametrize(
    ("fingerprint", "status", "detail"),
    [
        (
            '{"embedding": null}',
            "fail",
            'the fingerprint does not say how long the vectors are; run "karazhan sync --reembed"',
        ),
        ("not json", "skip", "not checked while the meta rows are damaged"),
    ],
)
def test_doctor_of_vectors_whose_fingerprint_is_lost(
    tower: Tower, docs: Path, spy: Spy, fingerprint: str, status: str, detail: str
) -> None:
    two_documents(tower, docs)
    change(tower, "UPDATE meta SET value = ? WHERE key = 'fingerprint'", fingerprint)

    assert check_vectors(tower) == (status, detail)


# The command line.


def run(tower: Tower, *args: str) -> Result:
    command, *options = args
    home = str(tower.path.parent.parent)
    return CliRunner().invoke(main, [command, "--tower", home, *options])


def test_sync_says_what_it_embedded_and_status_what_the_tower_holds(
    tower: Tower, docs: Path, spy: Spy
) -> None:
    write_files(docs, {"a.txt": "text\n"})

    first = run(tower, "sync")

    assert (first.exit_code, first.stderr) == (0, "")
    assert first.stdout.splitlines()[-1] == f"embedded 1 passage with {HASHING} (1 vector)"
    assert "vectors     1\n" in run(tower, "status").stdout
    document = json.loads(run(tower, "sync", "--json", "--reembed").stdout)
    assert document["embedding"] == {
        "model": HASHING,
        "embedded": 1,
        "truncated": 0,
        "vectors": 1,
    }
    status = json.loads(run(tower, "status", "--json").stdout)
    assert (status["vectors"], status["truncated_vectors"], status["stale_vectors"]) == (1, 0, 0)


def test_sync_and_status_say_that_vectors_are_stale(tower: Tower, docs: Path, spy: Spy) -> None:
    write_files(docs, {"a.txt": "text\n"})
    run(tower, "sync")
    spy.version = 2

    synced = run(tower, "sync")

    assert (synced.exit_code, synced.stderr) == (0, f"karazhan: {_aran.STALE_VECTORS}\n")
    assert synced.stdout.splitlines()[-1] == f"embedded 0 passages with {HASHING} (1 vector)"
    line = 'vectors     1, 1 stale: run "karazhan sync --reembed"\n'
    assert line in run(tower, "status").stdout


def test_status_counts_the_vectors_of_the_start_of_a_passage(
    tower: Tower, docs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(docs, {"a.txt": "a text that is longer than the eight tokens of this model\n"})
    files = model_files()
    put_model(fake_model(monkeypatch, files, max_tokens=8), files)

    synced = run(tower, "sync")

    assert synced.stderr == (
        f"karazhan: 1 passage is longer than the 8 tokens {DEFAULT_MODEL} reads; only its start"
        " is in its vector\n"
    )
    assert "vectors     1, 1 of the start of a passage only\n" in run(tower, "status").stdout


def test_sync_shows_the_embedding_progress_at_a_terminal(
    tower: Tower, docs: Path, spy: Spy, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(docs, {"a.txt": "text\n"})
    monkeypatch.setattr("karazhan._cli._is_terminal", lambda: True)

    result = run(tower, "sync")

    assert "\rembedding: 1/1" in result.stderr
    assert "embedding" not in result.stdout


def test_sync_reembed_with_a_dry_run_is_a_usage_error(tower: Tower) -> None:
    result = run(tower, "sync", "--reembed", "--dry-run")

    assert result.exit_code == 2
    assert "--reembed and --dry-run cannot be used together" in result.stderr


def test_sync_that_cannot_embed_is_one_line_and_exit_1(tower: Tower, docs: Path, spy: Spy) -> None:
    write_files(docs, {"a.txt": "text\n"})
    spy.fail_after = 0

    result = run(tower, "sync")

    assert (result.exit_code, result.stdout) == (1, "")
    assert result.stderr == f"karazhan: cannot embed with {HASHING}: the model broke\n"


def test_the_report_of_an_embedding_is_public() -> None:
    assert "EmbeddingReport" in karazhan.__all__
