"""What a sync guarantees over any tree of documents: faithful passages, and nothing to redo."""

import sqlite3  # noqa: TID251 - reads back the passages and documents, which the API does not return
import tempfile
from contextlib import closing
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from karazhan import Tower
from karazhan._maiden import redact
from karazhan._parsers import decode, parser_for
from tests._documents import (
    HTML_ELEMENTS,
    MARKDOWN_ELEMENTS,
    MINIFIED_HTML_ELEMENTS,
    PYTHON_ELEMENTS,
    RST_ELEMENTS,
    SECRETS,
    TEXT_ELEMENTS,
    document_of,
)

# A name that no built-in exclusion matches: a directory called "build" or "venv" is left out.
NAME = st.text(alphabet="abcdefghij", min_size=1, max_size=4).map("n{}".format)
STEMS = st.one_of(NAME, st.tuples(NAME, NAME).map("/".join))
FILES = st.one_of(
    st.tuples(st.just(".md"), document_of(MARKDOWN_ELEMENTS)),
    st.tuples(st.just(".txt"), document_of(TEXT_ELEMENTS)),
    st.tuples(st.just(".rst"), document_of(RST_ELEMENTS)),
    # Documents with credentials in them, which the sync redacts before it cuts passages.
    st.tuples(st.just(".md"), document_of(st.one_of(MARKDOWN_ELEMENTS, SECRETS))),
    st.tuples(st.just(".txt"), document_of(st.one_of(TEXT_ELEMENTS, SECRETS))),
    st.tuples(st.just(".rst"), document_of(st.one_of(RST_ELEMENTS, SECRETS))),
    st.tuples(st.just(".html"), document_of(HTML_ELEMENTS)),
    st.tuples(st.just(".htm"), st.lists(MINIFIED_HTML_ELEMENTS, max_size=30).map("".join)),
    st.tuples(st.just(".py"), document_of(PYTHON_ELEMENTS)),
)
TREES = st.dictionaries(STEMS, FILES, min_size=1, max_size=4)

Row = tuple[int, str, int, int, int, str]


def passages_of(tower: Tower) -> list[Row]:
    """Every passage as (id, document path, ordinal, start line, end line, text)."""
    with closing(sqlite3.connect(tower.path)) as raw:
        return raw.execute(
            "SELECT p.id, d.path, p.ordinal, p.start_line, p.end_line, p.text FROM passages p"
            " JOIN documents d ON d.id = p.document_id ORDER BY d.path, p.ordinal"
        ).fetchall()


def write_tree(root: Path, tree: dict[str, tuple[str, str]]) -> dict[str, str]:
    """Write the files below ``root`` as they are, without newline translation; paths to texts."""
    texts = {}
    for stem, (suffix, text) in tree.items():
        path = root / f"{stem}{suffix}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        texts[f"{stem}{suffix}"] = text
    return texts


def assert_faithful(passages: list[Row], texts: dict[str, str]) -> None:
    """Each passage lies inside its document and, from a verbatim parser, is its source lines.

    The lines are those of the text after redaction, which keeps every line of the file in place.
    The text of an HTML or Python passage is extracted, so it need not equal the slice.
    """
    for _id, path, _ordinal, start, end, text in passages:
        parser = parser_for(path)
        assert parser is not None
        source = decode(texts[path].encode("utf-8"))[0]
        lines = redact(source)[0].split("\n")
        assert len(lines) == len(source.split("\n"))
        assert 1 <= start <= end <= len(lines)
        if parser.verbatim:
            assert text == "\n".join(lines[start - 1 : end])


@settings(max_examples=40)
@given(tree=TREES)
def test_every_passage_lies_inside_its_document_and_reproduces_its_text(
    tree: dict[str, tuple[str, str]],
) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        texts = write_tree(Path(scratch) / "source", tree)
        with Tower.create(Path(scratch) / "tower") as tower:
            tower.add_source(Path(scratch) / "source", name="docs")

            report = tower.sync()

            passages = passages_of(tower)
            assert report.sources[0].added == len(tree)
            assert report.passages == len(passages)
            assert_faithful(passages, texts)
            if any("AKIA" in text or "PRIVATE KEY" in text for text in texts.values()):
                assert report.redacted > 0


@settings(max_examples=40)
@given(tree=TREES)
def test_a_second_sync_changes_nothing(tree: dict[str, tuple[str, str]]) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        write_tree(Path(scratch) / "source", tree)
        with Tower.create(Path(scratch) / "tower") as tower:
            tower.add_source(Path(scratch) / "source", name="docs")
            tower.sync()
            before = passages_of(tower)

            [again] = tower.sync().sources

            assert (again.added, again.changed, again.renamed, again.removed) == (0, 0, 0, 0)
            assert again.unchanged == len(tree)
            assert again.skipped == ()
            assert passages_of(tower) == before


@settings(max_examples=40)
@given(
    tree=TREES, appended=st.sampled_from(["\n\nmore words here\n", "\nmore\n", "\n\n## New\n\nx\n"])
)
def test_an_edit_leaves_the_other_documents_alone_and_the_passages_faithful(
    tree: dict[str, tuple[str, str]], appended: str
) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch) / "source"
        texts = write_tree(root, tree)
        edited = sorted(texts)[0]
        with Tower.create(Path(scratch) / "tower") as tower:
            tower.add_source(root, name="docs")
            tower.sync()
            before = passages_of(tower)

            texts[edited] += appended
            (root / edited).write_bytes(texts[edited].encode("utf-8"))
            [report] = tower.sync().sources

            after = passages_of(tower)
            assert_faithful(after, texts)
            assert report.unchanged == len(tree) - report.changed
            assert [row for row in after if row[1] != edited] == [
                row for row in before if row[1] != edited
            ]


def search_index_is_in_step(tower: Tower) -> bool:
    """Whether the search index holds the passages, each with the title and path of its document."""
    with closing(sqlite3.connect(tower.path)) as raw:
        indexed = raw.execute(
            "SELECT rowid, text, heading_path, title, path FROM passages_fts ORDER BY rowid"
        ).fetchall()
        stored = raw.execute(
            "SELECT p.id, p.text, p.heading_path, d.title, d.path FROM passages p"
            " JOIN documents d ON d.id = p.document_id ORDER BY p.id"
        ).fetchall()
    return indexed == stored


@settings(max_examples=40)
@given(tree=TREES, appended=st.sampled_from(["\n\nmore words here\n", "\n\n## New\n\nx\n"]))
def test_the_search_index_follows_every_sync(
    tree: dict[str, tuple[str, str]], appended: str
) -> None:
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch) / "source"
        texts = write_tree(root, tree)
        first, *rest = sorted(texts)
        with Tower.create(Path(scratch) / "tower") as tower:
            tower.add_source(root, name="docs")

            tower.sync()
            assert search_index_is_in_step(tower)

            (root / first).write_bytes((texts[first] + appended).encode("utf-8"))
            for name in rest[:1]:
                (root / name).unlink()
            tower.sync()
            assert search_index_is_in_step(tower)

            tower.purge(path=first)
            assert search_index_is_in_step(tower)
