"""Attumen's full-text index: kept in step with the passages by the store, and its tokenizer."""

import re
import sqlite3  # noqa: TID251 - reads and writes the index the API does not return
from collections.abc import Iterator
from contextlib import closing
from importlib import resources
from pathlib import Path

import pytest

from karazhan import Tower, _attumen
from tests._documents import AWS
from tests._git import write_files

SECTIONS = "# Guide\n\n## Alpha\n\nalpha text\n\n## Beta\n\nbeta text\n"
OTHER = "# Other\n\nunrelated words\n"
Row = tuple[object, ...]


@pytest.fixture
def tower(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Tower]:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    with Tower.create(tmp_path / "tower") as opened:
        yield opened


def rows(tower: Tower, sql: str, *values: object) -> list[Row]:
    with closing(sqlite3.connect(tower.path)) as raw:
        return raw.execute(sql, values).fetchall()


def indexed(tower: Tower) -> list[Row]:
    return rows(
        tower, "SELECT rowid, text, heading_path, title, path FROM passages_fts ORDER BY rowid"
    )


def stored(tower: Tower) -> list[Row]:
    """What the index must hold: each passage with the title and path of its document."""
    return rows(
        tower,
        "SELECT p.id, p.text, p.heading_path, d.title, d.path FROM passages p"
        " JOIN documents d ON d.id = p.document_id ORDER BY p.id",
    )


def found(tower: Tower, query: str) -> list[str]:
    """The paths of the documents with a passage the index finds for an FTS5 query."""
    return [
        str(row[0])
        for row in rows(
            tower,
            "SELECT DISTINCT d.path FROM passages_fts f JOIN passages p ON p.id = f.rowid"
            " JOIN documents d ON d.id = p.document_id WHERE passages_fts MATCH ? ORDER BY d.path",
            query,
        )
    ]


def add_source(tower: Tower, tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "docs"
    root.mkdir(exist_ok=True)
    write_files(root, files)
    tower.add_source(root, name="docs")
    return root


def test_the_tokenizer_of_the_migration_is_the_one_the_fingerprint_records() -> None:
    sql = (resources.files("karazhan") / "_migrations" / "0004_search_index.sql").read_text("utf-8")

    assert re.findall(r"tokenize = '([^']*)'", sql) == [_attumen.TOKENIZER]
    assert _attumen.tokenizer_fingerprint() == {"tokenize": _attumen.TOKENIZER}


def test_a_new_tower_has_an_index_that_finds_nothing(tower: Tower) -> None:
    assert indexed(tower) == []
    assert rows(tower, "SELECT count(*) FROM passages_fts WHERE passages_fts MATCH 'a*'") == [(0,)]


def test_an_added_document_is_indexed_with_its_title_heading_path_and_file_path(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, {"guides/a.md": SECTIONS, "b.md": OTHER})

    tower.sync()

    assert indexed(tower) == stored(tower)
    assert len(indexed(tower)) > 2
    assert found(tower, "text: alpha") == ["guides/a.md"]
    assert found(tower, "heading_path: alpha") == ["guides/a.md"]
    assert found(tower, "title: other") == ["b.md"]
    assert found(tower, "path: guides") == ["guides/a.md"]


def test_the_index_stems_and_ignores_diacritics_and_case(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, {"a.md": "# Café\n\nThe Resumés were running quickly.\n"})

    tower.sync()

    assert found(tower, "cafe") == found(tower, "RESUME") == found(tower, "run") == ["a.md"]


def test_a_changed_document_replaces_its_terms_and_leaves_the_others(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path, {"a.md": SECTIONS, "b.md": OTHER})
    tower.sync()
    before = {row[0]: row for row in indexed(tower)}

    write_files(root, {"a.md": SECTIONS.replace("beta text", "gamma words")})
    tower.sync()

    assert indexed(tower) == stored(tower)
    assert found(tower, "gamma") == ["a.md"]
    assert found(tower, '"beta text"') == []
    assert found(tower, "alpha") == ["a.md"]
    assert [row for row in indexed(tower) if row[4] == "b.md"] == [
        before[row[0]] for row in indexed(tower) if row[4] == "b.md"
    ]


def test_a_renamed_document_is_found_under_its_new_path_only(tower: Tower, tmp_path: Path) -> None:
    root = add_source(tower, tmp_path, {"a.md": SECTIONS, "b.md": OTHER})
    tower.sync()
    (root / "moved").mkdir()
    (root / "a.md").rename(root / "moved" / "renamed.md")

    tower.sync()

    assert indexed(tower) == stored(tower)
    assert found(tower, "path: moved") == ["moved/renamed.md"]
    assert found(tower, "path: a") == []


def test_a_new_title_or_path_reaches_the_passages_of_that_document_alone(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, {"a.md": SECTIONS, "b.md": OTHER})
    tower.sync()

    with closing(sqlite3.connect(tower.path)) as raw:
        raw.execute("UPDATE documents SET title = 'Retitled' WHERE path = 'a.md'")
        raw.commit()
        assert indexed(tower) == stored(tower)
        raw.execute("UPDATE documents SET path = 'renamed.md' WHERE path = 'a.md'")
        raw.commit()

    assert indexed(tower) == stored(tower)
    assert {row[3:] for row in indexed(tower)} == {
        ("Retitled", "renamed.md"),
        ("Other", "b.md"),
    }


def test_a_removed_document_leaves_the_index(tower: Tower, tmp_path: Path) -> None:
    root = add_source(tower, tmp_path, {"a.md": SECTIONS, "b.md": OTHER})
    tower.sync()

    (root / "a.md").unlink()
    tower.sync()

    assert indexed(tower) == stored(tower)
    assert found(tower, "alpha OR beta OR guide") == []
    assert found(tower, "other") == ["b.md"]


def test_a_removed_source_takes_its_passages_out_of_the_index(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, {"a.md": SECTIONS})
    other = tmp_path / "second"
    other.mkdir()
    write_files(other, {"b.md": OTHER})
    tower.add_source(other, name="second")
    tower.sync()

    tower.remove_source("docs")

    assert indexed(tower) == stored(tower)
    assert found(tower, "alpha") == []
    assert found(tower, "other") == ["b.md"]
    assert rows(tower, "SELECT count(*) FROM passages_fts_content") == [(1,)]


@pytest.mark.parametrize("selection", ["source", "path", "text"])
def test_a_purge_takes_what_it_removes_out_of_the_index(
    tower: Tower, tmp_path: Path, selection: str
) -> None:
    add_source(tower, tmp_path, {"a.md": SECTIONS, "b.txt": "# Other\n\nunrelated words\n"})
    tower.sync()

    if selection == "source":
        tower.purge(source="docs")
    elif selection == "path":
        tower.purge(path="a.md")
    else:
        tower.purge(text="alpha text")

    assert indexed(tower) == stored(tower)
    assert found(tower, "alpha") == []
    if selection != "source":
        assert found(tower, "unrelated") == ["b.txt"]


def test_the_index_holds_the_redacted_text_not_the_secret(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, {"a.md": f"# Notes\n\nThe key is {AWS} for now.\n"})

    tower.sync()

    assert indexed(tower) == stored(tower)
    assert found(tower, f'"{AWS}"') == []
    assert found(tower, "REDACTED") == ["a.md"]
    assert found(tower, '"aws-access-token"') == ["a.md"]
    assert AWS.encode() not in tower.path.read_bytes()


def test_a_sync_records_the_tokenizer_it_indexed_with(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, {"a.md": SECTIONS})
    assert tower.status().fingerprint["tokenizer"] is None

    tower.sync()

    assert tower.status().fingerprint["tokenizer"] == {"tokenize": _attumen.TOKENIZER}
    assert tower.status().stale_documents == 0
