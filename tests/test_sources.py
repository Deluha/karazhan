"""Sources through the Python API: registering, listing and removing them, and the registry."""

import os
import re
import sqlite3  # noqa: TID251 - plants documents and passages, which only a sync will write
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from karazhan import KarazhanError, SourceInfo, SourceNotFoundError, Tower, _sources
from karazhan._cli import main
from karazhan._ignore import IgnoreRules
from karazhan._sources import (
    AUTO,
    SOURCES,
    DirectorySource,
    GitSource,
    Scan,
    SkippedFile,
    SourceFile,
    _is_moved,
    detect_kind,
)
from karazhan._tower import sources_to_dict
from tests._git import commit, git, remove_git_folder, write_files
from tests._towers import RUNNING_AS_ROOT, make_undecodable, refuse_stat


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


def test_a_folder_whose_path_is_not_utf8_is_refused_as_a_source(
    tower: Tower, tmp_path: Path
) -> None:
    make_undecodable(tmp_path, b"bad\xff", directory=True)

    with pytest.raises(KarazhanError) as caught:
        tower.add_source(os.fsdecode(os.fsencode(tmp_path) + os.fsencode(os.sep) + b"bad\xff"))

    assert str(caught.value) == (
        f"{tmp_path.resolve()}{os.sep}bad\\udcff is not a valid UTF-8 path;"
        " rename it to add it as a source"
    )
    assert table_counts(tower)[0] == 0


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


BAD_NAME = os.fsdecode(b"bad\xff")  # what the command line gives for the bytes of a bad name


@pytest.mark.parametrize(
    "call",
    [
        lambda tower: tower.remove_source(BAD_NAME),
        lambda tower: tower.sync([BAD_NAME]),
        lambda tower: tower.sync(["docs", BAD_NAME], dry_run=True),
        lambda tower: tower.purge(source=BAD_NAME),
        lambda tower: tower.purge(source=BAD_NAME, dry_run=True),
        lambda tower: tower.purge(source=BAD_NAME, path="*.md"),
        lambda tower: tower.purge(source=BAD_NAME, text="x", dry_run=True),
    ],
)
def test_a_source_name_that_is_not_utf8_is_an_unknown_source_not_a_crash(
    tower: Tower, tmp_path: Path, call: Callable[[Tower], object]
) -> None:
    tower.add_source(folder(tmp_path, "docs"))

    with pytest.raises(SourceNotFoundError, match=r"no source named 'bad\\udcff'; .*source list"):
        call(tower)
    assert [source.name for source in tower.sources()] == ["docs"]


@pytest.mark.parametrize(
    "arguments",
    [
        ["source", "remove", BAD_NAME],
        ["sync", BAD_NAME],
        ["sync", "--dry-run", BAD_NAME],
        ["purge", "--source", BAD_NAME, "--dry-run"],
        ["purge", "--source", BAD_NAME, "--yes"],
        ["purge", "--source", BAD_NAME, "--path", "*.md", "--dry-run"],
        ["purge", "--source", BAD_NAME, "--text", "x", "--yes", "--json"],
    ],
)
def test_the_command_line_says_so_in_one_line_for_a_name_that_is_not_utf8(
    tower: Tower, tmp_path: Path, arguments: list[str]
) -> None:
    tower.add_source(folder(tmp_path, "docs"))

    result = CliRunner().invoke(main, [*arguments, "--tower", str(tmp_path / "tower")])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (
        "karazhan: no source named 'bad\\udcff'; \"karazhan source list\" shows the sources\n"
    )


def test_a_source_cannot_be_named_with_bytes_that_are_not_utf8(
    tower: Tower, tmp_path: Path
) -> None:
    docs = folder(tmp_path, "docs")

    with pytest.raises(KarazhanError, match="the source name is not valid UTF-8; choose another"):
        tower.add_source(docs, name=BAD_NAME)
    result = CliRunner().invoke(
        main, ["source", "add", str(docs), "--name", BAD_NAME, "--tower", str(tmp_path / "tower")]
    )

    assert result.exit_code == 1
    assert result.stderr == (
        "karazhan: the source name is not valid UTF-8; choose another with --name\n"
    )
    assert tower.sources() == []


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


# Scanning: what a source offers once the ignore rules have had their say.


def link(path: Path, target: Path, *, directory: bool = False) -> None:
    try:
        path.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("this system cannot create symbolic links")


def paths_of(scan_files: tuple[SourceFile, ...]) -> list[str]:
    return [file.path for file in scan_files]


def test_a_directory_scan_offers_its_files_in_path_order_with_their_size_and_time(
    tmp_path: Path,
) -> None:
    write_files(
        tmp_path, {"z.md": "# Z\n", "a.md": "# A\n", "sub/deeper/c.txt": "abc", "sub/b.md": "b"}
    )

    scan = DirectorySource(tmp_path, {}).scan(IgnoreRules())

    assert paths_of(scan.files) == ["a.md", "sub/b.md", "sub/deeper/c.txt", "z.md"]
    assert (scan.revision, scan.revision_dirty, scan.ignored, scan.skipped) == (None, None, 0, ())
    deeper = scan.files[2]
    assert (deeper.size, deeper.modified_ns) == (
        3,
        (tmp_path / "sub" / "deeper" / "c.txt").stat().st_mtime_ns,
    )
    assert deeper.read_bytes() == b"abc"


def test_a_directory_scan_leaves_out_what_the_ignore_rules_name(tmp_path: Path) -> None:
    write_files(
        tmp_path,
        {
            "kept.md": "",
            ".gitignore": "*.tmp\ndrafts/\n",
            ".karazhanignore": "secret.md\n!restored.tmp\n",
            "scratch.tmp": "",
            "restored.tmp": "",
            "secret.md": "",
            "drafts/a.md": "",
            "node_modules/x.js": "",
            ".env": "KEY=1",
            "sub/.karazhanignore": "local.md\n",
            "sub/local.md": "",
            "sub/kept.md": "",
        },
    )

    scan = DirectorySource(tmp_path, {}).scan(IgnoreRules())

    assert paths_of(scan.files) == [
        ".gitignore",
        ".karazhanignore",
        "kept.md",
        "restored.tmp",
        "sub/.karazhanignore",
        "sub/kept.md",
    ]
    # scratch.tmp, secret.md and .env; drafts/, node_modules/ and sub/local.md count once each
    assert scan.ignored == 6


def test_an_empty_directory_scans_to_nothing(tmp_path: Path) -> None:
    scan = DirectorySource(tmp_path, {}).scan(IgnoreRules())

    assert (scan.files, scan.ignored, scan.skipped) == ((), 0, ())


def test_a_scan_does_not_walk_below_an_excluded_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(tmp_path, {"build/a/b/c.md": "", "ok.md": ""})
    listed: list[str] = []
    real_scandir = os.scandir

    def spy(path: Path) -> Any:
        listed.append(Path(path).name)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", spy)

    scan = DirectorySource(tmp_path, {}).scan(IgnoreRules())

    assert (paths_of(scan.files), scan.ignored, scan.skipped) == (["ok.md"], 1, ())
    assert listed == [tmp_path.name]


def test_a_name_that_is_not_utf8_is_skipped_once_and_never_walked(tmp_path: Path) -> None:
    write_files(tmp_path, {"ok.md": ""})
    make_undecodable(tmp_path, b"bad\xff.md")
    make_undecodable(tmp_path, b"dir\xff", directory=True)
    make_undecodable(tmp_path / os.fsdecode(b"dir\xff"), b"inner.md")

    scan = DirectorySource(tmp_path, {}).scan(IgnoreRules())

    assert paths_of(scan.files) == ["ok.md"]
    assert scan.skipped == (
        SkippedFile("bad\\udcff.md", "unreadable", "the file name is not valid UTF-8"),
        SkippedFile("dir\\udcff", "unreadable", "the file name is not valid UTF-8"),
    )


def test_a_name_that_is_not_utf8_but_is_ignored_is_ignored_not_skipped(tmp_path: Path) -> None:
    write_files(tmp_path, {".gitignore": "*.tmp\n", "ok.md": ""})
    make_undecodable(tmp_path, b"bad\xff.tmp")

    scan = DirectorySource(tmp_path, {}).scan(IgnoreRules())

    assert (paths_of(scan.files), scan.skipped, scan.ignored) == (
        [".gitignore", "ok.md"],
        (),
        1,
    )


def test_a_directory_that_cannot_be_listed_is_skipped_not_fatal(tmp_path: Path) -> None:
    if os.name == "nt" or RUNNING_AS_ROOT:
        pytest.skip("needs a permission bit that stops this user")
    write_files(tmp_path, {"locked/a.md": "", "ok.md": ""})
    (tmp_path / "locked").chmod(0o000)

    try:
        scan = DirectorySource(tmp_path, {}).scan(IgnoreRules())
    finally:
        (tmp_path / "locked").chmod(0o700)

    assert paths_of(scan.files) == ["ok.md"]
    [skipped] = scan.skipped
    assert (skipped.path, skipped.reason) == ("locked", "unreadable")


def test_a_folder_that_cannot_be_examined_for_a_virtual_environment_mark_does_not_abort_the_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(tmp_path, {"locked/a.md": "", "ok.md": ""})
    refuse_stat(monkeypatch, "pyvenv.cfg")  # Path.is_file raised on this on Python 3.11 to 3.13

    scan = DirectorySource(tmp_path, {}).scan(IgnoreRules())

    assert (paths_of(scan.files), scan.skipped) == (["locked/a.md", "ok.md"], ())


def test_a_folder_that_can_be_listed_but_not_searched_is_skipped_not_fatal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(tmp_path, {"locked/a.md": "", "ok.md": ""})
    refuse_stat(monkeypatch, "locked/.gitignore", lstat=True)  # mode r--: no search bit
    refuse_stat(monkeypatch, "locked/.karazhanignore", lstat=True)

    scan = DirectorySource(tmp_path, {}).scan(IgnoreRules())

    assert paths_of(scan.files) == ["ok.md"]
    assert scan.skipped == (SkippedFile("locked", "unreadable", "Permission denied"),)


def test_a_link_to_a_file_that_cannot_be_examined_is_skipped_as_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(tmp_path, {"locked/a.md": "", "ok.md": ""})
    link(tmp_path / "via.md", tmp_path / "locked" / "a.md")
    refuse_stat(monkeypatch, "via.md")  # as when "locked" has no search bit for this user

    scan = DirectorySource(tmp_path.resolve(), {}).scan(IgnoreRules())

    assert paths_of(scan.files) == ["locked/a.md", "ok.md"]
    assert scan.skipped == (SkippedFile("via.md", "unreadable", "Permission denied"),)


def test_a_file_link_inside_the_source_is_followed_and_one_that_leaves_it_is_skipped(
    tmp_path: Path,
) -> None:
    root, elsewhere = tmp_path / "root", tmp_path / "elsewhere"
    write_files(root, {"real.md": "# Real\n"})
    write_files(elsewhere, {"secret.md": "# Secret\n"})
    link(root / "inside.md", root / "real.md")
    link(root / "outside.md", elsewhere / "secret.md")

    scan = DirectorySource(root.resolve(), {}).scan(IgnoreRules())

    assert paths_of(scan.files) == ["inside.md", "real.md"]
    assert scan.files[0].size == len("# Real\n")
    assert scan.skipped == (
        SkippedFile(
            "outside.md", "symlink_outside", f"points to {(elsewhere / 'secret.md').resolve()}"
        ),
    )


def test_a_file_link_to_something_the_rules_exclude_is_ignored_not_indexed(tmp_path: Path) -> None:
    write_files(
        tmp_path,
        {
            ".gitignore": "drafts/\n*.tmp\n",
            ".env": "KEY=1",
            "node_modules/x.md": "# Dependency\n",
            "drafts/d.md": "# Draft\n",
            "scratch.tmp": "",
            "real.md": "# Real\n",
            "sub/ok.md": "# Ok\n",
        },
    )
    link(tmp_path / "settings.txt", tmp_path / ".env")
    link(tmp_path / "dep.md", tmp_path / "node_modules" / "x.md")
    link(tmp_path / "draft.md", tmp_path / "drafts" / "d.md")
    link(tmp_path / "scratch.txt", tmp_path / "scratch.tmp")
    link(tmp_path / "sub" / "up.md", tmp_path / "real.md")  # a target the rules keep
    link(tmp_path / "sub" / "same.md", Path("ok.md"))  # a relative link, kept

    scan = DirectorySource(tmp_path.resolve(), {}).scan(IgnoreRules())

    assert paths_of(scan.files) == [
        ".gitignore",
        "real.md",
        "sub/ok.md",
        "sub/same.md",
        "sub/up.md",
    ]
    # .env, node_modules/, drafts/ and scratch.tmp count once each, and so do the four links to them
    assert (scan.ignored, scan.skipped) == (8, ())


def test_a_file_link_to_a_target_the_built_in_rules_exclude_by_another_case_is_ignored(
    tmp_path: Path,
) -> None:
    write_files(
        tmp_path, {".ENV": "KEY=1", "Node_Modules/x.md": "# Dependency\n", "real.md": "# Real\n"}
    )
    link(tmp_path / "settings.txt", tmp_path / ".ENV")
    link(tmp_path / "dep.md", tmp_path / "Node_Modules" / "x.md")

    scan = DirectorySource(tmp_path.resolve(), {}).scan(IgnoreRules())

    assert paths_of(scan.files) == ["real.md"]
    assert (scan.ignored, scan.skipped) == (4, ())


def test_a_directory_link_is_never_followed(tmp_path: Path) -> None:
    root, elsewhere = tmp_path / "root", tmp_path / "elsewhere"
    write_files(root, {"real/a.md": "", "b.md": ""})
    write_files(elsewhere, {"secret.md": ""})
    link(root / "outward", elsewhere, directory=True)
    link(root / "inward", root / "real", directory=True)

    scan = DirectorySource(root.resolve(), {}).scan(IgnoreRules())

    assert paths_of(scan.files) == ["b.md", "real/a.md"]
    assert scan.skipped == ()


def test_a_directory_that_is_a_junction_is_never_followed_nor_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(tmp_path, {"junction/secret.md": "", "real/a.md": "", "b.md": ""})
    # Real junctions exist on Windows only: this one is told apart as Windows would tell it.
    monkeypatch.setattr(_sources, "_is_junction", lambda entry, root, path: path == "junction")

    scan = DirectorySource(tmp_path, {}).scan(IgnoreRules())

    assert paths_of(scan.files) == ["b.md", "real/a.md"]
    assert (scan.skipped, scan.ignored) == ((), 0)


def test_a_directory_that_leads_elsewhere_is_told_from_one_that_does_not(tmp_path: Path) -> None:
    root, elsewhere = tmp_path / "root", tmp_path / "elsewhere"
    write_files(root, {"real/a.md": ""})
    write_files(elsewhere, {"secret.md": ""})
    link(root / "outward", elsewhere, directory=True)
    link(root / "inward", root / "real", directory=True)

    with os.scandir(root) as entries:
        moved = {entry.name: _is_moved(entry, root.resolve(), entry.name) for entry in entries}

    assert moved == {"real": False, "outward": True, "inward": True}


@pytest.mark.skipif(sys.version_info >= (3, 12), reason="3.12 asks the entry, whatever the system")
@pytest.mark.parametrize(("name", "expected"), [("posix", False), ("nt", True)])
def test_a_directory_that_leads_elsewhere_is_taken_for_a_junction_on_windows_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, expected: bool
) -> None:
    write_files(tmp_path, {"real/a.md": ""})
    monkeypatch.setattr(_sources, "_is_moved", lambda entry, root, path: True)
    monkeypatch.setattr(_sources, "os", SimpleNamespace(name=name, path=os.path))

    with os.scandir(tmp_path) as entries:
        [entry] = entries
        assert _sources._is_junction(entry, tmp_path, "real") is expected


@pytest.mark.skipif(os.name != "nt", reason="junctions exist on Windows only")
def test_a_real_junction_out_of_the_source_is_not_followed(tmp_path: Path) -> None:
    import _winapi

    root, elsewhere = tmp_path / "root", tmp_path / "elsewhere"
    write_files(root, {"a.md": ""})
    write_files(elsewhere, {"secret.md": ""})
    _winapi.CreateJunction(str(elsewhere), str(root / "junction"))  # type: ignore[attr-defined,unused-ignore]

    scan = DirectorySource(root.resolve(), {}).scan(IgnoreRules())

    assert paths_of(scan.files) == ["a.md"]
    assert (scan.skipped, scan.ignored) == ((), 0)


def test_a_link_the_rules_exclude_is_not_reported_and_a_broken_one_is_left_out(
    tmp_path: Path,
) -> None:
    root, elsewhere = tmp_path / "root", tmp_path / "elsewhere"
    write_files(root, {".gitignore": "ignored.md\n", "a.md": ""})
    write_files(elsewhere, {"secret.md": ""})
    link(root / "ignored.md", elsewhere / "secret.md")
    link(root / "broken.md", root / "missing.md")

    scan = DirectorySource(root.resolve(), {}).scan(IgnoreRules())

    assert paths_of(scan.files) == [".gitignore", "a.md"]
    assert (scan.ignored, scan.skipped) == (1, ())


def git_scan(root: Path) -> Scan:
    return GitSource(root.resolve(), {}).scan(IgnoreRules())


def test_a_git_scan_offers_the_tracked_files_at_the_commit(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    commit(repo, {"docs/b.md": "# B\n", "a.txt": "a"}, "second")
    write_files(repo, {"untracked.md": "# Not tracked\n"})

    scan = git_scan(repo)

    assert paths_of(scan.files) == ["README.md", "a.txt", "docs/b.md"]
    assert scan.revision == git(repo, "rev-parse", "HEAD").strip()
    assert (scan.revision_dirty, scan.ignored, scan.skipped) == (False, 0, ())
    assert scan.files[2].read_bytes() == b"# B\n"


def test_a_git_scan_says_when_a_tracked_file_differs_from_the_commit(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    write_files(repo, {"untracked.md": "x"})
    assert git_scan(repo).revision_dirty is False

    write_files(repo, {"README.md": "# Changed\n"})

    assert git_scan(repo).revision_dirty is True
    assert git_scan(repo).files[0].size == len("# Changed\n")


def test_a_repository_with_no_commit_has_no_revision_and_no_files(tmp_path: Path) -> None:
    empty = folder(tmp_path, "empty")
    git(empty, "init", "-q")
    write_files(empty, {"a.md": "# A\n"})

    scan = git_scan(empty)

    assert (scan.revision, scan.revision_dirty, scan.files, scan.ignored) == (None, None, (), 0)


def test_a_git_scan_reads_karazhanignore_and_the_built_in_rules_but_not_gitignore(
    tmp_path: Path,
) -> None:
    repo = repository(tmp_path)
    commit(
        repo,
        {
            ".gitignore": "*.md\n",
            ".karazhanignore": "private/\nsecret.txt\n",
            "kept.md": "# Tracked despite the pattern\n",
            "private/a.txt": "",
            "secret.txt": "",
            ".env": "KEY=1",
            "vendor/lib.py": "",
            "docs/.karazhanignore": "local.txt\n",
            "docs/local.txt": "",
            "docs/kept.txt": "",
        },
        "rules",
    )
    git(repo, "add", "-f", "kept.md")
    git(repo, "commit", "-q", "-m", "forced")

    scan = git_scan(repo)

    assert paths_of(scan.files) == [
        ".gitignore",
        ".karazhanignore",
        "README.md",
        "docs/.karazhanignore",
        "docs/kept.txt",
        "kept.md",
    ]
    assert scan.ignored == 5


def test_a_tracked_name_that_is_not_utf8_is_skipped(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    make_undecodable(repo, b"bad\xff.md")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "second")

    scan = git_scan(repo)

    assert paths_of(scan.files) == ["README.md"]
    assert scan.skipped == (
        SkippedFile("bad\\udcff.md", "unreadable", "the file name is not valid UTF-8"),
    )


def test_a_tracked_file_in_a_folder_that_cannot_be_searched_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = repository(tmp_path)
    commit(repo, {"locked/a.md": "# A\n"}, "second")
    refuse_stat(monkeypatch, "locked/.karazhanignore", lstat=True)

    scan = git_scan(repo)

    assert paths_of(scan.files) == ["README.md"]
    assert scan.skipped == (SkippedFile("locked/a.md", "unreadable", "Permission denied"),)


def test_a_tracked_file_deleted_from_the_working_tree_is_simply_absent(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    commit(repo, {"gone.md": "x", "kept.md": "y"}, "two")
    (repo / "gone.md").unlink()

    scan = git_scan(repo)

    assert paths_of(scan.files) == ["README.md", "kept.md"]
    assert (scan.skipped, scan.revision_dirty) == ((), True)


def test_a_tracked_link_is_skipped_and_counted(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    link(repo / "readme-link.md", repo / "README.md")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "link")

    scan = git_scan(repo)

    assert git(repo, "ls-files", "-s").count("120000") == 1
    assert (paths_of(scan.files), scan.ignored, scan.skipped) == (["README.md"], 1, ())


def test_a_tracked_directory_replaced_by_a_link_out_of_the_tree_is_skipped(
    tmp_path: Path,
) -> None:
    repo = repository(tmp_path)
    commit(repo, {"docs/a.md": "# A\n"}, "docs")
    elsewhere = folder(tmp_path, "elsewhere")
    write_files(elsewhere, {"a.md": "# Secret\n"})
    (repo / "docs" / "a.md").unlink()
    (repo / "docs").rmdir()
    link(repo / "docs", elsewhere, directory=True)

    scan = git_scan(repo)

    assert paths_of(scan.files) == ["README.md"]
    assert scan.skipped == (
        SkippedFile("docs/a.md", "symlink_outside", "docs leads outside the source"),
    )


def test_a_git_scan_never_writes_to_the_repository(tmp_path: Path) -> None:
    repo = repository(tmp_path)
    os.utime(repo / "README.md", ns=(1, 1))  # stale stat data: git status would refresh the index
    index = (repo / ".git" / "index").read_bytes()

    git_scan(repo)

    assert (repo / ".git" / "index").read_bytes() == index


def test_a_git_scan_without_git_is_one_clean_error_naming_the_source_and_the_remedy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = repository(tmp_path)
    monkeypatch.setenv("PATH", "")

    with pytest.raises(KarazhanError) as caught:
        git_scan(repo)

    assert str(caught.value).startswith(f"cannot run git for the source {repo.resolve()}: ")
    assert str(caught.value).endswith(
        "install git, or remove the source and add it with --kind directory"
    )
    assert "\n" not in str(caught.value)


def test_a_git_scan_of_a_folder_that_is_no_longer_a_repository_is_skipped(
    tmp_path: Path,
) -> None:
    plain = folder(tmp_path, "plain")

    scan = git_scan(plain)

    assert (scan.files, scan.revision) == ((), None)
    assert scan.skipped == (SkippedFile("", "unreadable", "no longer the top of a git work tree"),)


def test_a_git_failure_other_than_no_repository_is_git_s_own_error_not_a_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = repository(tmp_path)
    stderr = (
        f"fatal: detected dubious ownership in repository at '{repo}'\n"
        "To add an exception for this directory, call:\n\n"
        f"\tgit config --global --add safe.directory {repo}\n"
    )
    monkeypatch.setattr(
        _sources,
        "_git",
        lambda root, *arguments: subprocess.CompletedProcess(["git"], 128, b"", stderr.encode()),
    )

    with pytest.raises(KarazhanError) as caught:
        git_scan(repo)

    assert str(caught.value) == (
        f"git failed in the source {repo.resolve()}:"
        f" git config --global --add safe.directory {repo}"
    )
    assert "\n" not in str(caught.value)


@pytest.mark.parametrize("call", ["detect", "scan"])
def test_git_runs_in_the_c_locale_so_its_messages_can_be_matched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    repo = repository(tmp_path).resolve()
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setenv("KARAZHAN_TEST_KEPT", "yes")
    run = subprocess.run
    seen: list[dict[str, str]] = []

    def spy(*arguments: Any, **keywords: Any) -> Any:
        seen.append(keywords["env"])
        return run(*arguments, **keywords)

    monkeypatch.setattr(subprocess, "run", spy)

    if call == "detect":
        assert GitSource.detect(repo)
    else:
        git_scan(repo)

    assert seen
    assert all(env["LC_ALL"] == "C" and env["KARAZHAN_TEST_KEPT"] == "yes" for env in seen)


def test_a_git_scan_of_a_folder_inside_another_repository_is_skipped_not_read_as_it(
    tmp_path: Path,
) -> None:
    outer = repository(tmp_path, "outer")
    inner = outer / "inner"
    inner.mkdir()
    git(inner, "init", "-q")
    commit(inner, {"a.md": "# A\n"}, "inner")
    remove_git_folder(inner)  # what remains is tracked by the repository around it
    git(outer, "add", "-A")
    git(outer, "commit", "-q", "-m", "outer")

    scan = git_scan(inner)

    assert (scan.files, scan.revision, scan.revision_dirty) == ((), None, None)
    assert scan.skipped == (SkippedFile("", "unreadable", "no longer the top of a git work tree"),)
