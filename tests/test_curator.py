"""The Curator's sync, through the Python API and the command line."""

import json
import logging
import os
import sqlite3  # noqa: TID251 - reads the rows the API does not return, and plants a damaged one
import sys
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from karazhan import (
    SkippedFile,
    SourceNotFoundError,
    SourceSync,
    SyncReport,
    Tower,
    TowerBusyError,
    TowerNeedsMigrationError,
    _chunker,
    _curator,
    _moroes,
)
from karazhan._cli import main
from karazhan._parsers import PARSERS
from karazhan._parsers.markdown import MarkdownParser
from karazhan._tower import Layout
from tests._git import commit, git
from tests._towers import SCHEMA, old_tower, writing

SECTIONS = "## Alpha\n\nalpha text\n\n## Beta\n\nbeta text\n\n## Gamma\n\ngamma text\n"
LONG_AGO = 1_000_000_000 * 10**9  # a modification time far from any sync: its stat is trusted


@pytest.fixture
def tower(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Tower]:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    with Tower.create(tmp_path / "tower") as opened:
        yield opened


def write(root: Path, files: dict[str, str | bytes]) -> None:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            path.write_text(content, encoding="utf-8")
        else:
            path.write_bytes(content)


def settle(root: Path, *names: str) -> None:
    """Make a file look as old as a real one would at its second sync: its stat is then trusted."""
    for name in names:
        os.utime(root / name, ns=(LONG_AGO, LONG_AGO))


def add_source(
    tower: Tower, tmp_path: Path, name: str = "docs", files: dict[str, str | bytes] | None = None
) -> Path:
    root = tmp_path / name
    root.mkdir()
    write(root, {"a.md": SECTIONS} if files is None else files)
    tower.add_source(root, name=name)
    return root


def rows(tower: Tower, sql: str, *values: object) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(tower.path)) as raw:
        return raw.execute(sql, values).fetchall()


def passage_rows(tower: Tower, path: str = "%") -> list[tuple[object, ...]]:
    """The passages of the documents whose path matches: id, path, ordinal, lines and text."""
    return rows(
        tower,
        "SELECT p.id, d.path, p.ordinal, p.start_line, p.end_line, p.text FROM passages p"
        " JOIN documents d ON d.id = p.document_id WHERE d.path LIKE ? ORDER BY d.path, p.ordinal",
        path,
    )


def ids(rows_: list[tuple[object, ...]]) -> list[object]:
    return [row[0] for row in rows_]


def only(report: SyncReport) -> SourceSync:
    [found] = report.sources
    return found


def counts(found: SourceSync) -> tuple[int, int, int, int, int]:
    return (found.added, found.changed, found.renamed, found.removed, found.unchanged)


def test_the_first_sync_adds_every_document_and_the_second_changes_nothing(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path, files={"a.md": SECTIONS, "b.txt": "plain words\n"})
    settle(root, "a.md", "b.txt")

    first = only(tower.sync())
    after_first = passage_rows(tower)
    second = only(tower.sync())

    assert counts(first) == (2, 0, 0, 0, 0)
    assert counts(second) == (0, 0, 0, 0, 2)
    assert passage_rows(tower) == after_first
    assert first.passages == second.passages == len(after_first) == 4


def test_an_unchanged_file_is_not_read_and_a_known_hash_is_not_parsed_again(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = add_source(tower, tmp_path)
    settle(root, "a.md")
    tower.sync()

    def forbidden(*_arguments: object) -> object:
        raise AssertionError("the file was read")

    monkeypatch.setattr(_curator, "_read", forbidden)

    assert counts(only(tower.sync())) == (0, 0, 0, 0, 1)


def test_a_file_touched_but_not_changed_is_read_but_not_parsed_again(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = add_source(tower, tmp_path)
    settle(root, "a.md")
    tower.sync()
    before = passage_rows(tower)
    os.utime(root / "a.md", ns=(LONG_AGO + 5 * 10**9, LONG_AGO + 5 * 10**9))

    def forbidden(*_arguments: object, **_keywords: object) -> object:
        raise AssertionError("the file was parsed again")

    monkeypatch.setattr(_curator, "decode", forbidden)
    report = only(tower.sync())

    assert counts(report) == (0, 0, 0, 0, 1)
    assert passage_rows(tower) == before
    assert rows(tower, "SELECT modified_ns FROM documents") == [(LONG_AGO + 5 * 10**9,)]
    # The new stat data is stored, so the next sync trusts it and does not read the file.
    monkeypatch.setattr(_curator, "_read", forbidden)
    assert counts(only(tower.sync())) == (0, 0, 0, 0, 1)


def test_a_file_changed_within_the_clocks_grain_with_the_same_size_and_time_is_still_found(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path, files={"a.md": "aaaa\n"})
    stamp = (root / "a.md").stat().st_mtime_ns
    tower.sync()  # the file is as young as the sync: its stat cannot be trusted

    (root / "a.md").write_text("bbbb\n", encoding="utf-8")
    os.utime(root / "a.md", ns=(stamp, stamp))
    report = only(tower.sync())

    assert counts(report) == (0, 1, 0, 0, 0)
    assert passage_rows(tower)[0][5] == "bbbb"


def test_the_stat_of_an_old_file_is_trusted(tower: Tower, tmp_path: Path) -> None:
    root = add_source(tower, tmp_path, files={"a.md": "aaaa\n"})
    settle(root, "a.md")
    tower.sync()

    (root / "a.md").write_text("bbbb\n", encoding="utf-8")  # the same size, the same time
    settle(root, "a.md")

    assert counts(only(tower.sync())) == (0, 0, 0, 0, 1)


def test_a_file_that_is_older_than_the_sync_by_two_seconds_is_trusted(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_source(tower, tmp_path)
    tower.sync()
    [(modified,)] = rows(tower, "SELECT modified_ns FROM documents")
    assert isinstance(modified, int)

    def forbidden(*_arguments: object) -> object:
        raise AssertionError("the file was read")

    monkeypatch.setattr(_curator, "_read", forbidden)
    for gap, trusted in ((1, False), (3, True)):
        synced = datetime.fromtimestamp(modified // 10**9 + gap, UTC).strftime(_moroes.ISO_TIME)
        with closing(sqlite3.connect(tower.path)) as raw:
            raw.execute("UPDATE documents SET synced_at = ?", (synced,))
            raw.commit()
        if trusted:
            assert counts(only(tower.sync())) == (0, 0, 0, 0, 1)
        else:
            with pytest.raises(AssertionError, match="the file was read"):
                tower.sync()


def test_editing_one_section_keeps_the_other_passages_rows(tower: Tower, tmp_path: Path) -> None:
    root = add_source(tower, tmp_path)
    tower.sync()
    before = passage_rows(tower)
    assert [row[5] for row in before] == [
        "## Alpha\n\nalpha text",
        "## Beta\n\nbeta text",
        "## Gamma\n\ngamma text",
    ]

    (root / "a.md").write_text(SECTIONS.replace("beta text", "beta words"), encoding="utf-8")
    report = only(tower.sync())
    after = passage_rows(tower)

    assert counts(report) == (0, 1, 0, 0, 0)
    assert [row[0] for row in after] != [row[0] for row in before]
    assert after[0] == before[0]
    assert after[2] == before[2]
    assert after[1][0] != before[1][0]
    assert after[1][5] == "## Beta\n\nbeta words"
    assert report.passages == 3


def test_a_section_added_in_front_renumbers_the_others_and_keeps_their_rows(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path)
    tower.sync()
    before = passage_rows(tower)

    (root / "a.md").write_text("## First\n\nfirst text\n\n" + SECTIONS, encoding="utf-8")
    only(tower.sync())
    after = passage_rows(tower)

    assert [row[2] for row in after] == [0, 1, 2, 3]
    assert [row[0] for row in after[1:]] == ids(before)
    assert [row[3] for row in after[1:]] == [5, 9, 13]  # the lines moved down with the text


def test_a_section_removed_swaps_and_duplicates_are_matched_in_order(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(
        tower, tmp_path, files={"a.md": "## A\n\nsame\n\n## B\n\nsame\n\n## A\n\nsame\n"}
    )
    tower.sync()
    before = passage_rows(tower)
    assert [row[5] for row in before] == ["## A\n\nsame", "## B\n\nsame", "## A\n\nsame"]

    (root / "a.md").write_text("## B\n\nsame\n\n## A\n\nsame\n", encoding="utf-8")
    only(tower.sync())
    after = passage_rows(tower)

    assert [row[5] for row in after] == ["## B\n\nsame", "## A\n\nsame"]
    # B keeps its row; the first A, which moved from 0 to 1, keeps its own, and the second A goes.
    assert ids(after) == [before[1][0], before[0][0]]
    assert rows(tower, "SELECT count(*) FROM passages") == [(2,)]


def test_a_renamed_file_keeps_its_document_and_its_passages(tower: Tower, tmp_path: Path) -> None:
    root = add_source(tower, tmp_path, files={"a.md": SECTIONS, "other.md": "# Other\n\nx\n"})
    tower.sync()
    document = rows(tower, "SELECT id FROM documents WHERE path = 'a.md'")
    before = passage_rows(tower, "a.md")

    (root / "moved").mkdir()
    (root / "a.md").rename(root / "moved" / "b.md")
    report = only(tower.sync())

    assert counts(report) == (0, 0, 1, 0, 1)
    assert rows(tower, "SELECT id FROM documents WHERE path = 'moved/b.md'") == document
    assert rows(tower, "SELECT count(*) FROM documents WHERE path = 'a.md'") == [(0,)]
    assert ids(passage_rows(tower, "moved/b.md")) == ids(before)


def test_a_renamed_file_is_not_parsed_again(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = add_source(tower, tmp_path)
    tower.sync()
    (root / "a.md").rename(root / "b.md")

    def forbidden(*_arguments: object, **_keywords: object) -> object:
        raise AssertionError("the file was parsed again")

    monkeypatch.setattr(_curator, "decode", forbidden)

    assert counts(only(tower.sync())) == (0, 0, 1, 0, 0)


def test_a_file_renamed_and_edited_is_an_addition_and_a_removal(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path)
    tower.sync()
    (root / "a.md").unlink()
    write(root, {"b.md": SECTIONS + "\nmore\n"})

    assert counts(only(tower.sync())) == (1, 0, 0, 1, 0)


def test_two_copies_of_a_removed_file_take_one_rename_and_one_addition(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path)
    tower.sync()
    (root / "a.md").unlink()
    write(root, {"b.md": SECTIONS, "c.md": SECTIONS})

    assert counts(only(tower.sync())) == (1, 0, 1, 0, 0)


def test_a_renamed_file_that_a_new_parser_reads_differently_is_renamed_and_parsed_again(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = add_source(tower, tmp_path)
    tower.sync()
    before = passage_rows(tower)
    (root / "a.md").rename(root / "b.md")
    monkeypatch.setattr(MarkdownParser, "version", 2)

    report = only(tower.sync())

    assert counts(report) == (0, 0, 1, 0, 0)
    assert ids(passage_rows(tower)) == ids(before)
    assert rows(tower, "SELECT path, parser_version FROM documents") == [("b.md", 2)]


def test_a_deleted_file_is_removed_with_its_passages(tower: Tower, tmp_path: Path) -> None:
    root = add_source(tower, tmp_path, files={"a.md": SECTIONS, "b.md": "# B\n\nb\n"})
    tower.sync()

    (root / "a.md").unlink()
    report = only(tower.sync())

    assert counts(report) == (0, 0, 0, 1, 1)
    assert rows(tower, "SELECT path FROM documents") == [("b.md",)]
    assert {row[1] for row in passage_rows(tower)} == {"b.md"}
    assert report.passages == 1


def test_a_directory_source_records_no_revision_and_the_sync_time(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path)

    report = tower.sync()

    assert (only(report).revision, only(report).revision_dirty) == (None, None)
    [info] = tower.sources()
    assert info.synced_at is not None
    assert (info.documents, info.passages) == (1, 3)


def test_a_git_source_records_the_commit_and_whether_the_work_tree_is_dirty(
    tower: Tower, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, {"README.md": "# Repo\n\nwords\n"}, "first")
    tower.add_source(repo, name="repo")

    clean = only(tower.sync())
    head = git(repo, "rev-parse", "HEAD").strip()
    (repo / "README.md").write_text("# Repo\n\nmore words\n", encoding="utf-8")
    dirty = only(tower.sync())

    assert (clean.kind, clean.revision, clean.revision_dirty) == ("git", head, False)
    assert (dirty.revision, dirty.revision_dirty) == (head, True)
    assert counts(dirty) == (0, 1, 0, 0, 0)
    [info] = tower.sources()
    assert (info.revision, info.revision_dirty) == (head, True)


def test_a_file_that_is_not_utf8_is_read_as_a_fallback_and_listed_every_time(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path, files={"old.txt": b"caf\xe9 au lait\n", "new.txt": "café\n"})
    settle(root, "old.txt", "new.txt")

    first = only(tower.sync())
    second = only(tower.sync())

    assert first.fallback_encoding == second.fallback_encoding == ("old.txt",)
    assert rows(tower, "SELECT path, encoding FROM documents ORDER BY path") == [
        ("new.txt", "utf-8"),
        ("old.txt", "cp1252"),
    ]
    assert passage_rows(tower, "old.txt")[0][5] == "café au lait"


def test_a_file_with_a_byte_order_mark_is_not_a_fallback(tower: Tower, tmp_path: Path) -> None:
    add_source(
        tower,
        tmp_path,
        files={"u16.txt": "hello\n".encode("utf-16"), "u8.txt": b"\xef\xbb\xbfhi\n"},
    )

    report = only(tower.sync())

    assert report.fallback_encoding == ()
    assert rows(tower, "SELECT path, encoding FROM documents ORDER BY path") == [
        ("u16.txt", "utf-16"),
        ("u8.txt", "utf-8"),
    ]


def test_files_no_parser_handles_are_counted_and_not_indexed(tower: Tower, tmp_path: Path) -> None:
    add_source(
        tower,
        tmp_path,
        files={"a.md": "# A\n\nx\n", "data.csv": "a,b\n", "image.png": b"\x89PNG", "NOTES": "x"},
    )

    report = only(tower.sync())

    assert (report.added, report.unsupported, report.skipped) == (1, 3, ())
    assert rows(tower, "SELECT path FROM documents") == [("a.md",)]


def test_ignored_files_are_counted_and_not_indexed(tower: Tower, tmp_path: Path) -> None:
    add_source(
        tower,
        tmp_path,
        files={
            "a.md": "# A\n",
            "b.md": "# B\n",
            ".gitignore": "b.md\n",
            "node_modules/pkg/readme.md": "# Dependency\n",
            ".env": "SECRET=1\n",
        },
    )

    report = only(tower.sync())

    assert (report.added, report.ignored) == (1, 3)
    assert rows(tower, "SELECT path FROM documents") == [("a.md",)]


def test_an_empty_file_is_a_document_with_no_passages(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, files={"empty.md": "", "blank.txt": "\n\n"})

    report = only(tower.sync())

    assert (report.added, report.passages) == (2, 0)
    assert rows(tower, "SELECT count(*) FROM documents") == [(2,)]


def test_the_title_the_parser_found_is_stored(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, files={"a.md": "# The Title\n\nwords\n", "b.txt": "words\n"})

    tower.sync()

    assert rows(tower, "SELECT path, title FROM documents ORDER BY path") == [
        ("a.md", "The Title"),
        ("b.txt", "b"),
    ]


def test_a_docstring_with_a_lone_surrogate_is_stored_with_a_replacement(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, files={"m.py": '"""Module docs \\ud800 here."""\n'})

    report = only(tower.sync())

    assert (report.added, report.passages) == (1, 1)
    assert "Module docs ? here." in str(passage_rows(tower)[0][5])


def test_the_stored_passages_match_the_report_for_every_source(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, "one", {"a.md": SECTIONS})
    add_source(tower, tmp_path, "two", {"b.md": "# B\n\nb\n"})

    report = tower.sync()

    assert [(s.name, s.passages) for s in report.sources] == [("one", 3), ("two", 1)]
    assert report.passages == rows(tower, "SELECT count(*) FROM passages")[0][0] == 4
    assert [(i.name, i.passages) for i in tower.sources()] == [("one", 3), ("two", 1)]


def test_sources_are_synced_by_name_or_as_asked(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, "beta", {"b.md": "# B\n"})
    add_source(tower, tmp_path, "alpha", {"a.md": "# A\n"})
    add_source(tower, tmp_path, "gamma", {"c.md": "# C\n"})

    assert [s.name for s in tower.sync().sources] == ["alpha", "beta", "gamma"]
    assert [s.name for s in tower.sync(["gamma", "alpha", "gamma"]).sources] == ["gamma", "alpha"]


def test_only_the_named_source_is_read(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path, "alpha", {"a.md": "# A\n"})
    add_source(tower, tmp_path, "beta", {"b.md": "# B\n"})

    report = tower.sync(["beta"])

    assert [s.name for s in report.sources] == ["beta"]
    assert rows(tower, "SELECT path FROM documents") == [("b.md",)]
    assert [(i.name, i.synced_at is None) for i in tower.sources()] == [
        ("alpha", True),
        ("beta", False),
    ]


def test_an_unknown_source_name_fails_before_anything_is_written(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, "alpha")

    with pytest.raises(SourceNotFoundError, match=r"no source named 'nope'; \"karazhan source"):
        tower.sync(["alpha", "nope"])

    assert rows(tower, "SELECT count(*) FROM documents") == [(0,)]
    assert tower.sources()[0].synced_at is None
    assert tower.status().fingerprint["chunker"] is None


def test_a_tower_without_sources_has_an_empty_report(tower: Tower) -> None:
    report = tower.sync()

    assert report.sources == ()
    assert report.to_dict() == {
        "schema_version": 1,
        "dry_run": False,
        "sources": [],
        "totals": {
            "added": 0,
            "changed": 0,
            "renamed": 0,
            "removed": 0,
            "unchanged": 0,
            "skipped": 0,
            "passages": 0,
        },
    }


@pytest.mark.skipif(sys.platform == "win32", reason="needs symbolic links")
def test_the_report_is_the_json_the_owner_signed_off(tower: Tower, tmp_path: Path) -> None:
    root = add_source(tower, tmp_path)
    write(tmp_path, {"outside.md": "# Outside\n"})
    write(root, {"data.csv": "a\n"})
    (root / "link.md").symlink_to(tmp_path / "outside.md")

    report = tower.sync()

    expected_skips = [
        {
            "path": "link.md",
            "reason": "symlink_outside",
            "detail": f"points to {(tmp_path / 'outside.md').resolve()}",
        }
    ]
    assert report.to_dict() == {
        "schema_version": 1,
        "dry_run": False,
        "sources": [
            {
                "name": "docs",
                "kind": "directory",
                "revision": None,
                "revision_dirty": None,
                "added": 1,
                "changed": 0,
                "renamed": 0,
                "removed": 0,
                "unchanged": 0,
                "skipped": expected_skips,
                "ignored": 0,
                "unsupported": 1,
                "fallback_encoding": [],
                "oversized_passages": 0,
                "passages": 3,
            }
        ],
        "totals": {
            "added": 1,
            "changed": 0,
            "renamed": 0,
            "removed": 0,
            "unchanged": 0,
            "skipped": len(expected_skips),
            "passages": 3,
        },
    }
    json.dumps(report.to_dict())
    assert isinstance(report, SyncReport)
    assert isinstance(only(report).skipped, tuple)


@pytest.mark.skipif(sys.platform == "win32", reason="needs symbolic links")
def test_a_previously_indexed_file_that_is_now_skipped_stays_indexed(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path, files={"a.md": "# A\n\nwords\n", "b.md": "# B\n\nb\n"})
    tower.sync()
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    (root / "a.md").unlink()
    (root / "a.md").symlink_to(outside)

    report = only(tower.sync())

    assert [(s.path, s.reason) for s in report.skipped] == [("a.md", "symlink_outside")]
    assert (report.removed, report.unchanged) == (0, 1)
    assert rows(tower, "SELECT path FROM documents ORDER BY path") == [("a.md",), ("b.md",)]
    assert report.passages == 2


@pytest.mark.parametrize(
    ("path", "covered"),
    [
        ("docs/a.md", True),  # the skipped directory holds it
        ("docs", True),
        ("docs2/a.md", False),  # not a path prefix of it, only a text prefix
        ("a.md", False),
    ],
)
def test_a_directory_that_could_not_be_listed_keeps_the_documents_below_it(
    path: str, covered: bool
) -> None:
    skipped = [SkippedFile("docs", "unreadable", "Permission denied")]

    assert _curator._covered(path, skipped) is covered


def test_a_source_that_could_not_be_listed_at_all_keeps_every_document() -> None:
    assert _curator._covered("any/path.md", [SkippedFile("", "unreadable", "No such file")])


def test_a_parser_bump_makes_documents_stale_and_a_sync_reparses_them_keeping_passages(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = add_source(tower, tmp_path, files={"a.md": SECTIONS, "b.txt": "text\n"})
    settle(root, "a.md", "b.txt")
    tower.sync()
    before = passage_rows(tower)
    assert tower.status().stale_documents == 0
    monkeypatch.setattr(MarkdownParser, "version", 2)

    assert tower.status().stale_documents == 1
    report = only(tower.sync())

    assert counts(report) == (0, 1, 0, 0, 1)
    assert passage_rows(tower) == before
    assert tower.status().stale_documents == 0
    assert tower.status().fingerprint["parsers"] == {
        "markdown": 2,
        "text": 1,
        "rst": 1,
        "html": 1,
        "python": 1,
    }


def test_a_chunker_bump_makes_every_document_stale_and_a_sync_rebuilds_the_chunks(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = add_source(tower, tmp_path, files={"a.md": SECTIONS, "b.txt": "text\n"})
    settle(root, "a.md", "b.txt")
    tower.sync()
    monkeypatch.setattr(_curator, "CHUNKER_VERSION", 2)
    monkeypatch.setattr(_curator, "chunker_fingerprint", lambda: {"version": 2})

    assert tower.status().stale_documents == 2
    report = only(tower.sync())

    assert counts(report) == (0, 2, 0, 0, 0)
    assert tower.status().stale_documents == 0
    assert tower.status().fingerprint["chunker"] == {"version": 2}
    assert rows(tower, "SELECT DISTINCT chunker_version FROM documents") == [(2,)]


def test_a_sync_records_what_the_tower_was_built_with_and_leaves_the_other_parts(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path)
    with closing(sqlite3.connect(tower.path)) as raw:
        raw.execute(
            "UPDATE meta SET value = ? WHERE key = 'fingerprint'",
            (json.dumps({**_moroes.EMPTY_FINGERPRINT, "tokenizer": {"kept": True}}),),
        )
        raw.commit()

    tower.sync()
    fingerprint = tower.status().fingerprint

    assert fingerprint["parsers"] == {name: parser.version for name, parser in PARSERS.items()}
    assert fingerprint["chunker"] == _chunker.chunker_fingerprint()
    assert (fingerprint["tokenizer"], fingerprint["redaction"], fingerprint["embedding"]) == (
        {"kept": True},
        None,
        None,
    )


def test_a_sync_stamps_who_wrote_the_tower_and_the_engine_prints_nothing(
    tower: Tower, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    add_source(tower, tmp_path)
    with closing(sqlite3.connect(tower.path)) as raw:
        raw.execute("UPDATE meta SET value = 'someone else' WHERE key = 'last_written_by'")
        raw.commit()

    tower.sync()

    assert capfd.readouterr() == ("", "")
    [(stamp,)] = rows(tower, "SELECT value FROM meta WHERE key = 'last_written_by'")
    assert str(stamp).startswith("karazhan ")


def test_a_second_writer_makes_a_sync_wait_and_fail(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_source(tower, tmp_path)
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)
    layout = Layout(tower.path.parent.parent)

    with writing(layout), pytest.raises(TowerBusyError):
        tower.sync()

    assert rows(tower, "SELECT count(*) FROM documents") == [(0,)]


def test_a_sync_logs_its_progress_for_a_listener(
    tower: Tower, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    add_source(tower, tmp_path, files={"a.md": "# A\n", "b.md": "# B\n", "c.csv": "x\n"})

    with caplog.at_level(logging.INFO, logger=_curator.progress.name):
        tower.sync()

    assert [r.getMessage() for r in caplog.records] == ["syncing docs: 1/2", "syncing docs: 2/2"]


def test_a_sync_logs_nothing_unless_someone_listens(
    tower: Tower, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    add_source(tower, tmp_path)

    tower.sync()

    assert caplog.records == []
    assert not _curator.progress.isEnabledFor(logging.INFO)


def test_an_older_tower_needs_migration_before_a_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_tower(tmp_path, monkeypatch)

    with Tower.open(tmp_path) as opened, pytest.raises(TowerNeedsMigrationError):
        opened.sync()


# The command line.


def run(*args: str) -> Result:
    return CliRunner().invoke(main, list(args))


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A directory that is the current one, with a tower in it in rollback-journal mode."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    run("init")
    return tmp_path


def make_source(home: Path, name: str, files: dict[str, str | bytes]) -> Path:
    root = home / name
    root.mkdir()
    write(root, files)
    assert run("source", "add", name).exit_code == 0
    return root


def test_sync_prints_the_signed_off_table(home: Path) -> None:
    make_source(home, "docs", {"a.md": SECTIONS, "b.md": "# B\n\nb\n", "data.csv": "x\n"})
    repo = home / "karazhan"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, {"README.md": "# Repo\n\nwords\n", "docs/a.md": "# A\n\na\n"}, "first")
    (repo / "README.md").write_text("# Repo\n\nmore words\n", encoding="utf-8")
    assert run("source", "add", "karazhan").exit_code == 0
    head = git(repo, "rev-parse", "HEAD").strip()[:7]

    result = run("sync")

    assert (result.exit_code, result.stderr) == (0, "")
    assert result.stdout == (
        "source    added  changed  renamed  removed  unchanged  skipped  passages  revision\n"
        "docs          2        0        0        0          0        0         4  -\n"
        "karazhan      2        0        0        0          0        0         2"
        f"  {head} (dirty)\n"
        "total         4        0        0        0          0        0         6\n"
    )


def test_sync_names_a_clean_revision_without_dirty(home: Path) -> None:
    repo = home / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, {"README.md": "# Repo\n"}, "first")
    run("source", "add", "repo")
    head = git(repo, "rev-parse", "HEAD").strip()[:7]

    lines = run("sync").stdout.splitlines()

    assert lines[1].endswith(f"  {head}")
    assert "dirty" not in "\n".join(lines)


def test_a_sync_of_a_synced_tower_says_nothing_changed(home: Path) -> None:
    root = make_source(home, "docs", {"a.md": SECTIONS})
    settle(root, "a.md")
    run("sync")

    result = run("sync")

    assert result.stdout.splitlines()[1].split() == ["docs", "0", "0", "0", "0", "1", "0", "3", "-"]


def test_sync_with_a_name_syncs_that_source_only(home: Path) -> None:
    make_source(home, "alpha", {"a.md": "# A\n"})
    make_source(home, "beta", {"b.md": "# B\n"})

    result = run("sync", "beta")

    assert [line.split()[0] for line in result.stdout.splitlines()] == ["source", "beta", "total"]


def test_sync_with_no_sources_says_how_to_add_one(home: Path) -> None:
    result = run("sync")

    assert (result.exit_code, result.stderr) == (0, "")
    assert result.stdout == 'no sources; add one with "karazhan source add PATH"\n'


def test_sync_with_no_sources_in_json_is_an_empty_report(home: Path) -> None:
    document = json.loads(run("sync", "--json").stdout)

    assert (document["sources"], document["totals"]["added"], document["dry_run"]) == ([], 0, False)


def test_sync_json_is_the_report(home: Path) -> None:
    make_source(home, "docs", {"a.md": SECTIONS})

    result = run("sync", "--json")

    assert result.stderr == ""
    document = json.loads(result.stdout)
    assert document["schema_version"] == 1
    assert document["sources"][0]["added"] == 1
    assert document["totals"]["passages"] == 3
    with Tower.open(home) as opened:
        assert opened.sync().unchanged == 1


def test_an_unknown_source_is_one_clean_line_and_exit_1(home: Path) -> None:
    make_source(home, "docs", {"a.md": "# A\n"})

    result = run("sync", "nope")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (
        "karazhan: no source named 'nope'; \"karazhan source list\" shows the sources\n"
    )
    assert "Traceback" not in result.stderr
    assert run("status", "--json").stdout.count('"documents": 0') == 1


def test_sync_on_an_older_tower_exits_3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    old_tower(tmp_path, monkeypatch)

    result = run("sync")

    assert result.exit_code == 3
    assert result.stdout == ""
    assert f"has schema {SCHEMA} and this Karazhan needs" in result.stderr
    assert 'run "karazhan migrate"' in result.stderr


def test_sync_needs_a_tower(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    result = run("sync")

    assert result.exit_code == 1
    assert result.stderr.startswith("karazhan: tower not found in ")


@pytest.mark.skipif(sys.platform == "win32", reason="needs symbolic links")
def test_each_skipped_file_is_one_line_on_standard_error_and_the_exit_is_0(home: Path) -> None:
    root = make_source(home, "docs", {"a.md": "# A\n"})
    (root / "link.md").symlink_to(home / "outside.md")
    write(home, {"outside.md": "# Outside\n"})

    result = run("sync")

    assert result.exit_code == 0
    assert result.stderr == (
        f"karazhan: skipped docs/link.md: points to {(home / 'outside.md').resolve()}\n"
    )
    assert result.stdout.splitlines()[1].split()[6] == "1"


def test_verbose_counts_what_a_sync_leaves_out(home: Path) -> None:
    root = make_source(
        home,
        "docs",
        {"a.md": "# A\n", "old.txt": b"caf\xe9\n", "x.csv": "x\n", "y.csv": "y\n", ".env": "K=1\n"},
    )
    if sys.platform != "win32":
        (root / "link.md").symlink_to(home / "outside.md")
    write(home, {"outside.md": "# Outside\n"})

    verbose = run("sync", "--verbose")
    plain = run("sync")

    links = 0 if sys.platform == "win32" else 1
    assert verbose.stdout.endswith(
        "\n\ndocs: 1 ignored, 2 unsupported,"
        f" {links} symbolic links, 1 fallback encodings, 0 oversized passages\n"
    )
    assert "ignored" not in plain.stdout


def test_progress_is_shown_on_a_terminal_and_cleared_after(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_source(home, "docs", {"a.md": "# A\n", "b.md": "# B\n"})
    monkeypatch.setattr("karazhan._cli._is_terminal", lambda: True)

    result = run("sync")

    assert result.exit_code == 0
    assert result.stderr.startswith("\rsyncing docs: 1/2\rsyncing docs: 2/2")
    assert result.stderr.endswith("\r" + " " * len("syncing docs: 2/2") + "\r")
    assert result.stderr.count("karazhan:") == 0
    assert _curator.progress.handlers == []
    assert _curator.progress.propagate
    assert not _curator.progress.isEnabledFor(logging.INFO)


def test_progress_is_never_shown_when_piped_or_in_json(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_source(home, "docs", {"a.md": "# A\n"})

    assert run("sync").stderr == ""

    monkeypatch.setattr("karazhan._cli._is_terminal", lambda: True)
    result = run("sync", "--json")

    assert result.stderr == ""
    json.loads(result.stdout)


def test_the_sync_command_takes_the_options_every_command_takes() -> None:
    result = run("sync", "--help")

    assert result.exit_code == 0
    for option in ("--tower DIR", "--json", "--verbose"):
        assert option in result.output


def test_a_fallback_encoding_is_listed_in_json(home: Path) -> None:
    make_source(home, "docs", {"old.txt": b"caf\xe9\n"})

    document = json.loads(run("sync", "--json").stdout)

    assert document["sources"][0]["fallback_encoding"] == ["old.txt"]
