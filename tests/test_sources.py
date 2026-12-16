"""Sources through the Python API: registering, listing and removing them, and the registry."""

import re
import sqlite3  # noqa: TID251 - plants documents and passages, which only a sync will write
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from karazhan import KarazhanError, SourceInfo, SourceNotFoundError, Tower
from karazhan._sources import AUTO, SOURCES, DirectorySource, GitSource, detect_kind
from karazhan._tower import sources_to_dict
from tests._git import commit, git


@pytest.fixture
def tower(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Tower]:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    with Tower.create(tmp_path / "tower") as opened:
        yield opened


def folder(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


def repository(tmp_path: Path, name: str = "repo") -> Path:
    path = folder(tmp_path, name)
    git(path, "init", "-q")
    commit(path, {"README.md": "# Hello\n"}, "first")
    return path


def hold(tower: Tower, name: str, documents: int, passages_each: int) -> None:
    """Put documents and passages under a source, as a sync will."""
    with closing(sqlite3.connect(tower.path, isolation_level=None)) as raw:
        [source_id] = raw.execute("SELECT id FROM sources WHERE name = ?", (name,)).fetchone()
        for number in range(documents):
            document = raw.execute(
                "INSERT INTO documents (source_id, path, content_hash, size, modified_ns, parser,"
                " parser_version, chunker_version, synced_at)"
                " VALUES (?, ?, 'h', 1, 1, 'markdown', 1, 1, 't')",
                (source_id, f"{number}.md"),
            ).lastrowid
            for ordinal in range(passages_each):
                raw.execute(
                    "INSERT INTO passages (document_id, ordinal, heading_path, start_line,"
                    " end_line, text, content_hash) VALUES (?, ?, '[]', 1, 1, 'text', 'h')",
                    (document, ordinal),
                )


def table_counts(tower: Tower) -> tuple[int, int, int]:
    status = tower.status()
    return status.sources, status.documents, status.passages


def test_a_directory_is_registered_under_its_folders_name(tower: Tower, tmp_path: Path) -> None:
    docs = folder(tmp_path, "docs")

    added = tower.add_source(docs)

    assert added == SourceInfo(
        name="docs",
        kind="directory",
        location=docs.resolve(),
        documents=0,
        passages=0,
        added_at=added.added_at,
        synced_at=None,
        revision=None,
        revision_dirty=None,
    )
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", added.added_at)
    assert tower.sources() == [added]


def test_the_name_and_a_relative_path_are_honoured(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder(tmp_path, "docs")
    monkeypatch.chdir(tmp_path)

    added = tower.add_source("docs/../docs", name="handbook")

    assert (added.name, added.location) == ("handbook", (tmp_path / "docs").resolve())


def test_auto_picks_git_at_the_top_of_a_work_tree_and_directory_elsewhere(
    tower: Tower, tmp_path: Path
) -> None:
    repo = repository(tmp_path)
    inside = folder(repo, "docs")

    kinds = {
        "repo": tower.add_source(repo).kind,
        "inside": tower.add_source(inside, name="inside").kind,
        "plain": tower.add_source(folder(tmp_path, "plain")).kind,
    }

    assert kinds == {"repo": "git", "inside": "directory", "plain": "directory"}


def test_a_repository_with_no_commit_is_still_a_git_source(tower: Tower, tmp_path: Path) -> None:
    empty = folder(tmp_path, "empty")
    git(empty, "init", "-q")

    assert tower.add_source(empty).kind == "git"


def test_a_directory_can_be_chosen_over_git(tower: Tower, tmp_path: Path) -> None:
    assert tower.add_source(repository(tmp_path), kind="directory").kind == "directory"


def test_git_is_refused_for_a_folder_that_is_not_the_top_of_a_work_tree(
    tower: Tower, tmp_path: Path
) -> None:
    inside = folder(repository(tmp_path), "docs")

    for place in (inside, folder(tmp_path, "plain")):
        with pytest.raises(
            KarazhanError,
            match=rf"{re.escape(str(place.resolve()))} is not the top level of a git work tree"
            r" \(git must be installed\); use --kind auto",
        ):
            tower.add_source(place, kind="git")
    assert tower.sources() == []


def test_without_git_a_folder_is_a_directory_and_git_is_refused(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = repository(tmp_path)
    monkeypatch.setenv("PATH", "")

    assert not GitSource.detect(repo)
    assert tower.add_source(repo).kind == "directory"
    with pytest.raises(KarazhanError, match="git must be installed"):
        tower.add_source(repo, name="again", kind="git")


def test_an_unknown_kind_names_the_kinds_there_are(tower: Tower, tmp_path: Path) -> None:
    with pytest.raises(KarazhanError, match="unknown source kind 'wiki'; use one of auto, "):
        tower.add_source(folder(tmp_path, "docs"), kind="wiki")


def test_the_registry_holds_the_two_sources_and_tries_git_before_the_fallback(
    tmp_path: Path,
) -> None:
    assert list(SOURCES.items()) == [("git", GitSource), ("directory", DirectorySource)]
    assert AUTO not in SOURCES
    assert detect_kind(repository(tmp_path)) == "git"
    assert detect_kind(folder(tmp_path, "plain")) == "directory"


def test_a_name_taken_suggests_another(tower: Tower, tmp_path: Path) -> None:
    tower.add_source(folder(tmp_path, "docs"))
    other = folder(folder(tmp_path, "other"), "docs")

    with pytest.raises(
        KarazhanError, match="a source named 'docs' already exists; choose another name with --name"
    ):
        tower.add_source(other)
    assert tower.add_source(other, name="other-docs").name == "other-docs"


def test_a_location_registered_twice_names_the_source_that_has_it(
    tower: Tower, tmp_path: Path
) -> None:
    docs = folder(tmp_path, "docs")
    tower.add_source(docs)

    with pytest.raises(KarazhanError, match=rf"{re.escape(str(docs.resolve()))} is already the "):
        tower.add_source(docs / ".." / "docs", name="again")
    assert len(tower.sources()) == 1


def test_a_path_that_is_not_a_directory_is_refused(tower: Tower, tmp_path: Path) -> None:
    file = tmp_path / "notes.md"
    file.write_text("# Notes\n")

    with pytest.raises(KarazhanError, match=f"{re.escape(str(file.resolve()))} is not a directory"):
        tower.add_source(file)
    with pytest.raises(KarazhanError, match="does not exist"):
        tower.add_source(tmp_path / "missing")
    assert tower.sources() == []


def test_a_source_needs_a_name(tower: Tower, tmp_path: Path) -> None:
    with pytest.raises(KarazhanError, match="a source needs a name; give one with --name"):
        tower.add_source(folder(tmp_path, "docs"), name="")
    with pytest.raises(KarazhanError, match="a source needs a name"):
        tower.add_source(Path(tmp_path.anchor))


def test_sources_are_listed_by_name_with_what_they_hold(tower: Tower, tmp_path: Path) -> None:
    tower.add_source(folder(tmp_path, "zeta"))
    tower.add_source(folder(tmp_path, "alpha"))
    hold(tower, "alpha", documents=2, passages_each=3)

    listed = tower.sources()

    assert [(s.name, s.documents, s.passages) for s in listed] == [("alpha", 2, 6), ("zeta", 0, 0)]


def test_removing_a_source_deletes_its_documents_and_passages_and_no_file(
    tower: Tower, tmp_path: Path
) -> None:
    docs = folder(tmp_path, "docs")
    (docs / "a.md").write_text("# A\n")
    tower.add_source(docs)
    tower.add_source(folder(tmp_path, "keep"))
    hold(tower, "docs", documents=2, passages_each=2)
    hold(tower, "keep", documents=1, passages_each=1)

    removed = tower.remove_source("docs")

    assert (removed.name, removed.documents, removed.passages) == ("docs", 2, 4)
    assert [s.name for s in tower.sources()] == ["keep"]
    assert table_counts(tower) == (1, 1, 1)
    assert (docs / "a.md").read_text() == "# A\n"
    assert tower.doctor().ok


def test_removing_an_unknown_source_names_the_remedy(tower: Tower, tmp_path: Path) -> None:
    tower.add_source(folder(tmp_path, "docs"))

    with pytest.raises(SourceNotFoundError, match=r"no source named 'nope'; .*source list"):
        tower.remove_source("nope")
    assert isinstance(SourceNotFoundError("x"), KarazhanError)
    assert len(tower.sources()) == 1


def test_a_removed_name_and_location_can_be_registered_again(tower: Tower, tmp_path: Path) -> None:
    docs = folder(tmp_path, "docs")
    tower.add_source(docs)
    tower.remove_source("docs")

    assert tower.add_source(docs).name == "docs"


def test_the_json_documents(tower: Tower, tmp_path: Path) -> None:
    docs = folder(tmp_path, "docs")
    added = tower.add_source(docs)

    fields = {
        "name": "docs",
        "kind": "directory",
        "location": str(docs.resolve()),
        "documents": 0,
        "passages": 0,
        "added_at": added.added_at,
        "synced_at": None,
        "revision": None,
        "revision_dirty": None,
    }
    assert added.to_dict() == {"schema_version": 1, **fields}
    assert sources_to_dict(tower.sources()) == {"schema_version": 1, "sources": [fields]}
    assert sources_to_dict([]) == {"schema_version": 1, "sources": []}


def test_a_source_survives_closing_the_tower(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    docs = folder(tmp_path, "docs")
    with Tower.create(tmp_path / "tower") as created:
        created.add_source(docs)

    with Tower.open(tmp_path / "tower") as opened:
        assert [s.name for s in opened.sources()] == ["docs"]
    with pytest.raises(KarazhanError, match="is closed"):
        opened.sources()
