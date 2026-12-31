"""The Curator's sync, through the Python API and the command line."""

import errno
import json
import logging
import os
import sqlite3  # noqa: TID251 - reads the rows the API does not return, and plants a damaged one
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from karazhan import (
    SourceNotFoundError,
    SourceSync,
    SyncReport,
    Tower,
    TowerBusyError,
    TowerNeedsMigrationError,
    _chunker,
    _curator,
    _maiden,
    _moroes,
    _sources,
)
from karazhan._cli import main
from karazhan._curator import Redaction
from karazhan._parsers import PARSERS, decode
from karazhan._parsers.markdown import MarkdownParser
from karazhan._sources import SourceFile
from karazhan._tower import Layout
from tests._documents import AWS, BEGIN, BODY, END, GITHUB, key_block
from tests._git import (
    LONG_AGO,
    commit,
    git,
    remove_git_folder,
    repository,
    settle,
    write_files,
)
from tests._towers import (
    RUNNING_AS_ROOT,
    SCHEMA,
    make_undecodable,
    old_tower,
    reason_for_missing,
    refuse_stat,
    writing,
)

SECTIONS = "## Alpha\n\nalpha text\n\n## Beta\n\nbeta text\n\n## Gamma\n\ngamma text\n"


@pytest.fixture
def tower(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Tower]:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    with Tower.create(tmp_path / "tower") as opened:
        yield opened


def add_source(
    tower: Tower, tmp_path: Path, name: str = "docs", files: dict[str, str | bytes] | None = None
) -> Path:
    root = tmp_path / name
    root.mkdir()
    write_files(root, {"a.md": SECTIONS} if files is None else files)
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

    write_files(root, {"a.md": "bbbb\n"})
    os.utime(root / "a.md", ns=(stamp, stamp))
    report = only(tower.sync())

    assert counts(report) == (0, 1, 0, 0, 0)
    assert passage_rows(tower)[0][5] == "bbbb"


def test_the_stat_of_an_old_file_is_trusted(tower: Tower, tmp_path: Path) -> None:
    root = add_source(tower, tmp_path, files={"a.md": "aaaa\n"})
    settle(root, "a.md")
    tower.sync()

    write_files(root, {"a.md": "bbbb\n"})  # the same size, the same time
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

    write_files(root, {"a.md": SECTIONS.replace("beta text", "beta words")})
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

    write_files(root, {"a.md": "## First\n\nfirst text\n\n" + SECTIONS})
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

    write_files(root, {"a.md": "## B\n\nsame\n\n## A\n\nsame\n"})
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


def test_a_renamed_file_is_read_again_and_its_passages_keep_their_rows(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = add_source(tower, tmp_path)
    tower.sync()
    before = passage_rows(tower)
    (root / "a.md").rename(root / "b.md")
    decoded = []
    real = decode

    def spy(data: bytes) -> tuple[str, str]:
        decoded.append(data)
        return real(data)

    monkeypatch.setattr(_curator, "decode", spy)

    report = only(tower.sync())

    assert counts(report) == (0, 0, 1, 0, 0)
    assert len(decoded) == 1
    assert report.passages == len(before)
    after = passage_rows(tower)
    assert ids(after) == ids(before)
    assert [row[2:] for row in after] == [row[2:] for row in before]
    assert {row[1] for row in after} == {"b.md"}


def moved_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ruleset of one rule that runs only on a path under ``moved/``."""
    rule = _maiden._rule(
        {"id": "moved-rule", "regex": r"marker-\w+", "keywords": ["marker"], "path": r"^moved/"}
    )
    ruleset = _maiden._Ruleset((rule,), frozenset({"marker"}), ())
    monkeypatch.setattr(_maiden, "_ruleset", lambda: ruleset)


def test_a_renamed_file_is_redacted_under_its_new_path(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    moved_rule(monkeypatch)
    text = SECTIONS.replace("beta text", "marker-beta1 beta text")
    root = add_source(tower, tmp_path, files={"a.md": text})
    tower.sync()
    before = passage_rows(tower)
    assert "marker-beta1" in str(before[1][5])  # under a.md the rule does not run
    (root / "moved").mkdir()
    (root / "a.md").rename(root / "moved" / "a.md")

    dry = only(tower.sync(dry_run=True))
    report = only(tower.sync())

    assert (dry.renamed, dry.redacted) == (1, 1)
    assert counts(report) == (0, 0, 1, 0, 0)
    assert report.redactions == (Redaction("moved/a.md", "moved-rule", 7),)
    after = passage_rows(tower)
    assert [row[5] for row in after] == [
        "## Alpha\n\nalpha text",
        "## Beta\n\n[REDACTED:moved-rule] beta text",
        "## Gamma\n\ngamma text",
    ]
    # The two passages the rule did not touch keep their rows; the one it changed gets a new one.
    assert [row[0] for row in after[::2]] == [row[0] for row in before[::2]]
    assert after[1][0] != before[1][0]
    assert rows(tower, "SELECT path FROM documents") == [("moved/a.md",)]
    assert report.passages == 3


def test_a_file_that_moves_within_the_same_rules_is_not_redacted_differently(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    moved_rule(monkeypatch)
    text = SECTIONS.replace("beta text", "marker-beta1 beta text")
    root = add_source(tower, tmp_path, files={"moved/a.md": text})
    tower.sync()
    before = passage_rows(tower)
    (root / "moved" / "a.md").rename(root / "moved" / "b.md")

    report = only(tower.sync())

    assert (report.renamed, report.redacted) == (1, 1)
    assert ids(passage_rows(tower)) == ids(before)


def test_a_file_renamed_and_edited_is_an_addition_and_a_removal(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path)
    tower.sync()
    (root / "a.md").unlink()
    write_files(root, {"b.md": SECTIONS + "\nmore\n"})

    assert counts(only(tower.sync())) == (1, 0, 0, 1, 0)


def test_two_copies_of_a_removed_file_take_one_rename_and_one_addition(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path)
    tower.sync()
    (root / "a.md").unlink()
    write_files(root, {"b.md": SECTIONS, "c.md": SECTIONS})

    assert counts(only(tower.sync())) == (1, 0, 1, 0, 0)


def test_a_renamed_file_that_a_new_parser_reads_differently_is_renamed_and_parsed_again(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = add_source(tower, tmp_path)
    tower.sync()
    before = passage_rows(tower)
    (root / "a.md").rename(root / "b.md")
    newer = MarkdownParser.version + 1
    monkeypatch.setattr(MarkdownParser, "version", newer)

    report = only(tower.sync())

    assert counts(report) == (0, 0, 1, 0, 0)
    assert ids(passage_rows(tower)) == ids(before)
    assert rows(tower, "SELECT path, parser_version FROM documents") == [("b.md", newer)]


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
    write_files(repo, {"README.md": "# Repo\n\nmore words\n"})
    dirty = only(tower.sync())

    assert (clean.kind, clean.revision, clean.revision_dirty) == ("git", head, False)
    assert (dirty.revision, dirty.revision_dirty) == (head, True)
    assert counts(dirty) == (0, 1, 0, 0, 0)
    [info] = tower.sources()
    assert (info.revision, info.revision_dirty) == (head, True)


@pytest.mark.parametrize("kind", ["git", "directory"])
def test_a_source_whose_folder_is_gone_is_skipped_keeps_its_documents_and_is_not_stamped(
    tower: Tower, tmp_path: Path, kind: str
) -> None:
    files: dict[str, str | bytes] = {"a.md": "# A\n\nwords\n"}
    if kind == "git":
        root = repository(tmp_path, "gone", {"a.md": "# A\n\nwords\n"})
        tower.add_source(root, name="gone")
    else:
        root = add_source(tower, tmp_path, "gone", files)
    add_source(tower, tmp_path, "zeta", {"z.md": "# Z\n"})
    tower.sync()
    with closing(sqlite3.connect(tower.path)) as raw:  # an old stamp, so a new one shows
        raw.execute("UPDATE sources SET synced_at = '2000-01-01T00:00:00Z'")
        raw.commit()
    before = {info.name: info for info in tower.sources()}
    root.rename(tmp_path / "moved")

    report = tower.sync()

    gone, zeta = report.sources
    assert [(f.path, f.reason, f.detail) for f in gone.skipped] == [
        ("", "unreadable", reason_for_missing(root))
    ]
    assert (counts(gone), zeta.unchanged) == ((0, 0, 0, 0, 0), 1)
    assert rows(tower, "SELECT path FROM documents ORDER BY path") == [("a.md",), ("z.md",)]
    after = {info.name: info for info in tower.sources()}
    assert after["gone"] == before["gone"]  # no new stamp, and the commit it was read at stays
    assert after["gone"].synced_at == "2000-01-01T00:00:00Z"
    assert tower.doctor().ok


@pytest.mark.parametrize("enclosed", [True, False])
def test_a_git_source_that_is_no_longer_a_work_tree_top_keeps_its_documents_and_commit(
    tower: Tower, tmp_path: Path, enclosed: bool
) -> None:
    outer = repository(tmp_path, "outer", {"README.md": "# Outer\n"}) if enclosed else tmp_path
    inner = repository(outer, "inner", {"a.md": "# A\n\nwords\n"})
    tower.add_source(inner, name="inner")
    tower.sync()
    before = tower.sources()
    remove_git_folder(inner)
    if enclosed:  # the repository around it now tracks the same file, at another commit
        git(outer, "add", "-A")
        git(outer, "commit", "-q", "-m", "second")

    report = tower.sync()

    [skip] = only(report).skipped
    assert (skip.path, skip.reason, skip.detail) == (
        "",
        "unreadable",
        "no longer the top of a git work tree",
    )
    assert counts(only(report)) == (0, 0, 0, 0, 0)
    assert rows(tower, "SELECT path FROM documents") == [("a.md",)]
    assert tower.sources() == before  # the commit it was read at stays, and no new stamp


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
            "redacted": 0,
            "passages": 0,
        },
        "embedding": None,
    }


@pytest.mark.skipif(sys.platform == "win32", reason="needs symbolic links")
def test_the_report_is_the_json_the_owner_signed_off(tower: Tower, tmp_path: Path) -> None:
    root = add_source(tower, tmp_path)
    write_files(tmp_path, {"outside.md": "# Outside\n"})
    write_files(root, {"data.csv": "a\n"})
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
                "redacted": 0,
                "redactions": [],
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
            "redacted": 0,
            "passages": 3,
        },
        "embedding": None,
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


def refuse_listing(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """Make ``os.scandir`` fail with EACCES for ``folder``, as a folder with no read bit does."""
    real = os.scandir

    def scandir(path: Path) -> object:
        if Path(path) == folder:
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)


def test_a_directory_that_could_not_be_listed_keeps_the_documents_below_it(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files: dict[str, str | bytes] = {
        "docs/a.md": "# A\n",
        "docs2/a.md": "# A2\n",  # shares a text prefix with "docs", but is not below it
        "a.md": "# Top\n",
        "keep.md": "# Keep\n",
    }
    root = add_source(tower, tmp_path, "src", files)
    tower.sync()
    (root / "docs2" / "a.md").unlink()
    (root / "a.md").unlink()
    refuse_listing(monkeypatch, root.resolve() / "docs")

    report = only(tower.sync())

    assert [(f.path, f.reason) for f in report.skipped] == [("docs", "unreadable")]
    assert (report.removed, report.unchanged) == (2, 1)  # docs/a.md is neither
    assert rows(tower, "SELECT path FROM documents ORDER BY path") == [
        ("docs/a.md",),
        ("keep.md",),
    ]


def test_a_source_that_could_not_be_listed_at_all_keeps_every_document(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = add_source(tower, tmp_path, "src", {"a.md": "# A\n", "sub/b.md": "# B\n"})
    tower.sync()
    (root / "sub" / "b.md").unlink()
    refuse_listing(monkeypatch, root.resolve())

    report = only(tower.sync())

    assert [(f.path, f.reason) for f in report.skipped] == [("", "unreadable")]
    assert (report.removed, report.passages) == (0, 2)
    assert rows(tower, "SELECT path FROM documents ORDER BY path") == [("a.md",), ("sub/b.md",)]


def test_a_parser_bump_makes_documents_stale_and_a_sync_reparses_them_keeping_passages(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = add_source(tower, tmp_path, files={"a.md": SECTIONS, "b.txt": "text\n"})
    settle(root, "a.md", "b.txt")
    tower.sync()
    before = passage_rows(tower)
    assert tower.status().stale_documents == 0
    newer = MarkdownParser.version + 1
    monkeypatch.setattr(MarkdownParser, "version", newer)

    assert tower.status().stale_documents == 1
    report = only(tower.sync())

    assert counts(report) == (0, 1, 0, 0, 1)
    assert passage_rows(tower) == before
    assert tower.status().stale_documents == 0
    assert tower.status().fingerprint["parsers"] == {
        "markdown": newer,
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
            (json.dumps({**_moroes.EMPTY_FINGERPRINT, "embedding": {"kept": True}}),),
        )
        raw.commit()

    tower.sync()
    fingerprint = tower.status().fingerprint

    assert fingerprint["parsers"] == {name: parser.version for name, parser in PARSERS.items()}
    assert fingerprint["chunker"] == _chunker.chunker_fingerprint()
    assert fingerprint["redaction"] == {"ruleset": "gitleaks-8.30.1", "karazhan": 1}
    assert fingerprint["tokenizer"] == {"tokenize": "porter unicode61 remove_diacritics 2"}
    assert fingerprint["embedding"] == {"kept": True}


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


# Files that cannot be indexed: reported, skipped, never fatal.


def skipped(report: SyncReport) -> list[tuple[str, str]]:
    return [(file.path, file.reason) for file in only(report).skipped]


def tower_with_the_limit(tower: Tower) -> Tower:
    """The same tower, opened again so that it reads the environment's limit."""
    return Tower.open(tower.path.parent.parent)


def test_a_file_over_the_limit_is_skipped_before_it_is_read(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_MAX_FILE_SIZE", "100")
    add_source(tower, tmp_path, files={"big.md": "# Big\n\n" + "word " * 60, "small.md": "# S\n"})
    with tower_with_the_limit(tower) as limited:
        report = limited.sync()

    [file] = only(report).skipped
    assert (file.path, file.reason, file.detail) == (
        "big.md",
        "too_large",
        "307 B is over the 100 B limit",
    )
    assert counts(only(report)) == (1, 0, 0, 0, 0)
    assert rows(limited, "SELECT path FROM documents") == [("small.md",)]


def test_the_default_limit_is_a_mebibyte_and_the_detail_says_both_sizes(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, files={"dump.md": "x" * int(3.2 * 1024**2), "ok.md": "# Ok\n"})

    report = tower.sync()

    assert [(f.path, f.reason, f.detail) for f in only(report).skipped] == [
        ("dump.md", "too_large", "3.2 MiB is over the 1.0 MiB limit")
    ]


def test_a_file_of_exactly_the_limit_is_read(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_MAX_FILE_SIZE", "10")
    add_source(tower, tmp_path, files={"a.txt": "0123456789", "b.txt": "0123456789a"})

    with tower_with_the_limit(tower) as limited:
        report = limited.sync()

    assert (only(report).added, skipped(report)) == (1, [("b.txt", "too_large")])


def test_a_file_that_grew_after_the_scan_is_not_read_whole(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_MAX_FILE_SIZE", "100")
    root = add_source(tower, tmp_path, files={"a.md": "# A\n", "b.md": "# B\n"})
    real = SourceFile.read_bytes
    asked: list[int | None] = []

    def grow(self: SourceFile, limit: int | None = None) -> bytes:
        asked.append(limit)
        if self.path == "a.md":
            write_files(root, {"a.md": "# A\n" + "word " * 100_000})
        return real(self, limit)

    monkeypatch.setattr(SourceFile, "read_bytes", grow)

    with tower_with_the_limit(tower) as limited:
        report = limited.sync()

    assert asked == [101, 101]  # one byte past the limit, never the whole file
    assert [(f.path, f.reason, f.detail) for f in only(report).skipped] == [
        ("a.md", "too_large", "grew past the 100 B limit since it was scanned")
    ]
    assert rows(tower, "SELECT path FROM documents") == [("b.md",)]


def test_a_file_that_cannot_be_read_is_skipped_with_the_reason_of_the_system(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_source(tower, tmp_path, files={"a.md": "# A\n", "b.md": "# B\n"})
    real = SourceFile.read_bytes

    def refuse(self: SourceFile, limit: int | None = None) -> bytes:
        if self.path == "a.md":
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(self, limit)

    monkeypatch.setattr(SourceFile, "read_bytes", refuse)

    report = tower.sync()

    assert [(f.path, f.reason, f.detail) for f in only(report).skipped] == [
        ("a.md", "unreadable", "Permission denied")
    ]
    assert counts(only(report)) == (1, 0, 0, 0, 0)


@pytest.mark.skipif(
    sys.platform == "win32" or RUNNING_AS_ROOT, reason="needs a permission bit that stops this user"
)
def test_a_file_with_no_read_permission_is_unreadable(tower: Tower, tmp_path: Path) -> None:
    root = add_source(tower, tmp_path, files={"a.md": "# A\n", "secret.md": "# S\n"})
    (root / "secret.md").chmod(0)

    report = tower.sync()

    assert skipped(report) == [("secret.md", "unreadable")]
    assert only(report).added == 1


def test_a_file_with_a_nul_byte_is_binary_and_one_with_a_utf16_mark_is_not(
    tower: Tower, tmp_path: Path
) -> None:
    files: dict[str, str | bytes] = {
        "image.md": b"# Looks like text\n\x00\x01\x02",
        "late.txt": b"text " * 2000 + b"\x00",  # after the first 8 KiB: not looked at
        "wide.txt": "hello\n".encode("utf-16"),
        "plain.txt": "plain\n",
    }
    add_source(tower, tmp_path, files=files)

    report = tower.sync()

    assert skipped(report) == [("image.md", "binary")]
    assert (
        only(report).skipped[0].detail == "looks like a binary file: a NUL byte in the first 8 KiB"
    )
    assert rows(tower, "SELECT path FROM documents ORDER BY path") == [
        ("late.txt",),
        ("plain.txt",),
        ("wide.txt",),
    ]


@pytest.mark.parametrize("make_skipped", ["large", "binary", "unreadable"])
def test_an_indexed_file_that_can_no_longer_be_indexed_stays_and_is_reported(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make_skipped: str
) -> None:
    root = add_source(tower, tmp_path, files={"a.md": SECTIONS, "b.md": "# B\n\nb\n"})
    tower.sync()
    before = passage_rows(tower, "a.md")
    reason = {"large": "too_large", "binary": "binary", "unreadable": "unreadable"}[make_skipped]
    if make_skipped == "large":
        write_files(root, {"a.md": SECTIONS + "x" * (1024**2)})
    elif make_skipped == "binary":
        (root / "a.md").write_bytes(b"\x00" * 40)
    else:
        real = SourceFile.read_bytes

        def refuse(self: SourceFile, limit: int | None = None) -> bytes:
            if self.path == "a.md":
                raise OSError(errno.EIO, "Input/output error")
            return real(self, limit)

        monkeypatch.setattr(SourceFile, "read_bytes", refuse)
        os.utime(root / "a.md", ns=(LONG_AGO + 1, LONG_AGO + 1))

    report = tower.sync()

    assert skipped(report) == [("a.md", reason)]
    assert (only(report).removed, only(report).changed) == (0, 0)
    assert passage_rows(tower, "a.md") == before
    assert only(report).passages == len(passage_rows(tower))


def test_a_skip_does_not_stop_the_sync_of_the_files_after_it(tower: Tower, tmp_path: Path) -> None:
    add_source(
        tower,
        tmp_path,
        files={"a.md": b"\x00", "b.md": "# B\n", "c.md": "x" * (1024**2 + 1), "d.md": "# D\n"},
    )

    report = tower.sync()

    assert counts(only(report)) == (2, 0, 0, 0, 0)
    assert skipped(report) == [("a.md", "binary"), ("c.md", "too_large")]
    assert report.skipped == 2


def test_a_file_that_was_skipped_is_indexed_when_it_stops_being_skipped(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path, files={"a.md": b"\x00\x01"})
    assert only(tower.sync()).skipped != ()

    write_files(root, {"a.md": "# A\n\nnow text\n"})

    assert counts(only(tower.sync())) == (1, 0, 0, 0, 0)


# A dry run reports what a sync would do and writes nothing.


def database_state(tower: Tower) -> tuple[bytes, list[tuple[object, ...]]]:
    return tower.path.read_bytes(), rows(tower, "SELECT key, value FROM meta ORDER BY key")


def change_the_source(root: Path) -> None:
    """One of each: a changed, a renamed, a removed, an added and a skipped file."""
    write_files(
        root, {"a.md": SECTIONS.replace("beta text", "beta words"), "new.md": "# New\n\nnew\n"}
    )
    (root / "b.md").rename(root / "moved.md")
    (root / "c.md").unlink()
    write_files(root, {"binary.md": b"\x00"})


def test_a_dry_run_changes_no_byte_of_the_tower(tower: Tower, tmp_path: Path) -> None:
    files: dict[str, str | bytes] = {"a.md": SECTIONS, "b.md": "# B\n\nb\n", "c.md": "# C\n\nc\n"}
    root = add_source(tower, tmp_path, files=files)
    tower.sync()
    change_the_source(root)
    before = database_state(tower)

    report = tower.sync(dry_run=True)

    assert report.dry_run
    assert counts(only(report)) == (1, 1, 1, 1, 0)
    assert database_state(tower) == before
    assert [(i.synced_at is None) for i in tower.sources()] == [False]


def test_a_dry_run_of_a_tower_never_synced_leaves_the_fingerprint_empty(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path)
    before = database_state(tower)

    report = tower.sync(dry_run=True)

    assert only(report).added == 1
    assert database_state(tower) == before
    assert tower.status().fingerprint["chunker"] is None
    assert rows(tower, "SELECT count(*) FROM documents") == [(0,)]


def test_a_dry_run_reports_what_the_sync_after_it_does(tower: Tower, tmp_path: Path) -> None:
    files: dict[str, str | bytes] = {"a.md": SECTIONS, "b.md": "# B\n\nb\n", "c.md": "# C\n\nc\n"}
    root = add_source(tower, tmp_path, files=files)
    tower.sync()
    change_the_source(root)

    planned = tower.sync(dry_run=True).to_dict()
    done = tower.sync().to_dict()

    assert planned.pop("dry_run") is True
    assert done.pop("dry_run") is False
    assert planned == done
    assert only(tower.sync()).passages == done["totals"]["passages"]  # type: ignore[index]


def test_a_dry_run_takes_no_lock(tower: Tower, tmp_path: Path) -> None:
    add_source(tower, tmp_path)
    layout = Layout(tower.path.parent.parent)

    with writing(layout):
        report = tower.sync(dry_run=True)

    assert only(report).added == 1


def test_a_dry_run_still_names_an_unknown_source(tower: Tower) -> None:
    with pytest.raises(SourceNotFoundError):
        tower.sync(["nope"], dry_run=True)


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
    write_files(root, files)
    assert run("source", "add", name).exit_code == 0
    return root


def test_status_shows_the_tokenizer_a_sync_recorded(home: Path) -> None:
    make_source(home, "docs", {"a.md": SECTIONS})
    assert json.loads(run("status", "--json").stdout)["fingerprint"]["tokenizer"] is None

    assert run("sync").exit_code == 0

    document = json.loads(run("status", "--json").stdout)
    assert document["fingerprint"]["tokenizer"] == {
        "tokenize": "porter unicode61 remove_diacritics 2"
    }
    assert document["stale_documents"] == 0
    assert 'tokenizer {"tokenize": "porter unicode61 remove_diacritics 2"}' in run("status").stdout


def test_sync_prints_the_signed_off_table(home: Path) -> None:
    make_source(home, "docs", {"a.md": SECTIONS, "b.md": "# B\n\nb\n", "data.csv": "x\n"})
    repo = home / "karazhan"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, {"README.md": "# Repo\n\nwords\n", "docs/a.md": "# A\n\na\n"}, "first")
    write_files(repo, {"README.md": "# Repo\n\nmore words\n"})
    assert run("source", "add", "karazhan").exit_code == 0
    head = git(repo, "rev-parse", "HEAD").strip()[:7]

    result = run("sync")

    assert (result.exit_code, result.stderr) == (0, "")
    assert result.stdout == (
        "source    added  changed  renamed  removed  unchanged  skipped  redacted  passages"
        "  revision\n"
        "docs          2        0        0        0          0        0         0         4  -\n"
        "karazhan      2        0        0        0          0        0         0         2"
        f"  {head} (dirty)\n"
        "total         4        0        0        0          0        0         0         6\n"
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

    assert result.stdout.splitlines()[1].split() == [
        "docs",
        *("0", "0", "0", "0", "1", "0", "0", "3"),
        "-",
    ]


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
    write_files(home, {"outside.md": "# Outside\n"})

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
    write_files(home, {"outside.md": "# Outside\n"})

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


def test_a_warning_clears_the_progress_line_before_it_names_the_source_and_the_file(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = '"""Doc."""\n# a comment\nx = = 1\n'
    make_source(home, "docs", {"a.md": "# A\n", "zbad.py": broken})
    monkeypatch.setattr("karazhan._cli._is_terminal", lambda: True)

    result = run("sync")

    assert result.exit_code == 0
    warning = "karazhan: docs/zbad.py is not valid Python (line 3): its docstrings are not read\n"
    assert result.stderr == (
        "\rsyncing docs: 1/2"
        + "\r"
        + " " * len("syncing docs: 1/2")
        + "\r"
        + warning
        + "\rsyncing docs: 2/2"
        + "\r"
        + " " * len("syncing docs: 2/2")
        + "\r"
    )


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
    for option in ("--tower DIR", "--json", "--dry-run", "--verbose"):
        assert option in result.output


def test_a_fallback_encoding_is_listed_in_json(home: Path) -> None:
    make_source(home, "docs", {"old.txt": b"caf\xe9\n"})

    document = json.loads(run("sync", "--json").stdout)

    assert document["sources"][0]["fallback_encoding"] == ["old.txt"]


def one_line(result: Result, line: str) -> None:
    """The command skipped a file: exit 0 and the one stderr line, with nothing else in it."""
    assert result.exit_code == 0
    assert result.stderr == line + "\n"
    assert "Traceback" not in result.stderr
    assert result.exception is None


def test_a_file_over_the_limit_is_one_clean_line_and_the_exit_is_0(home: Path) -> None:
    make_source(home, "docs", {"dump.md": "x" * int(3.2 * 1024**2), "ok.md": "# Ok\n"})

    result = run("sync")

    one_line(result, "karazhan: skipped docs/dump.md: 3.2 MiB is over the 1.0 MiB limit")
    assert result.stdout.splitlines()[1].split()[:7] == ["docs", "1", "0", "0", "0", "0", "1"]


def test_the_limit_comes_from_the_environment_or_the_file(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_source(home, "docs", {"a.md": "# A\n\nsome words in here\n"})
    monkeypatch.setenv("KARAZHAN_MAX_FILE_SIZE", "10")

    from_the_environment = run("sync")

    monkeypatch.delenv("KARAZHAN_MAX_FILE_SIZE")
    (home / ".karazhan" / "config.toml").write_text("[sync]\nmax_file_size = 10\n")
    from_the_file = run("sync")

    for result in (from_the_environment, from_the_file):
        one_line(result, "karazhan: skipped docs/a.md: 24 B is over the 10 B limit")


def test_a_bad_limit_is_one_line_naming_where_it_came_from(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_source(home, "docs", {"a.md": "# A\n"})
    monkeypatch.setenv("KARAZHAN_MAX_FILE_SIZE", "lots")

    environment = run("sync")
    monkeypatch.delenv("KARAZHAN_MAX_FILE_SIZE")
    (home / ".karazhan" / "config.toml").write_text("[sync]\nmax_file_size = 0\n")
    file = run("sync")

    assert environment.exit_code == file.exit_code == 1
    assert environment.stderr == (
        "karazhan: KARAZHAN_MAX_FILE_SIZE is 'lots'; use a whole number of bytes above 0\n"
    )
    assert file.stderr == (
        f"karazhan: max_file_size in {home.resolve() / '.karazhan' / 'config.toml'} is 0;"
        " use a whole number of bytes above 0\n"
    )
    assert environment.stdout == file.stdout == ""


def test_an_unreadable_file_is_one_clean_line_and_the_exit_is_0(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_source(home, "docs", {"a.md": "# A\n", "locked.md": "# Locked\n"})
    real = SourceFile.read_bytes

    def refuse(self: SourceFile, limit: int | None = None) -> bytes:
        if self.path == "locked.md":
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(self, limit)

    monkeypatch.setattr(SourceFile, "read_bytes", refuse)

    result = run("sync")

    one_line(result, "karazhan: skipped docs/locked.md: Permission denied")
    assert result.stdout.splitlines()[1].split()[:7] == ["docs", "1", "0", "0", "0", "0", "1"]


def test_a_link_that_cannot_be_examined_is_one_clean_line_and_the_exit_is_0(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = make_source(home, "docs", {"a.md": "# A\n", "locked/b.md": "# B\n"})
    try:
        (root / "via.md").symlink_to(root / "locked" / "b.md")
    except (OSError, NotImplementedError):
        pytest.skip("this system cannot create symbolic links")
    refuse_stat(monkeypatch, "via.md")
    refuse_stat(monkeypatch, "pyvenv.cfg")  # the check of "locked" for a virtual environment

    result = run("sync")

    one_line(result, "karazhan: skipped docs/via.md: Permission denied")
    assert result.stdout.splitlines()[1].split()[:7] == ["docs", "2", "0", "0", "0", "0", "1"]


def test_a_folder_that_can_be_listed_but_not_searched_is_one_clean_line_and_the_exit_is_0(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_source(home, "docs", {"a.md": "# A\n", "locked/b.md": "# B\n"})
    refuse_stat(monkeypatch, "locked/.gitignore", lstat=True)  # mode r--, for any user

    result = run("sync")

    one_line(result, "karazhan: skipped docs/locked: Permission denied")
    assert result.stdout.splitlines()[1].split()[:7] == ["docs", "1", "0", "0", "0", "0", "1"]


def moved_hint(name: str) -> str:
    return f'karazhan: if the folder of {name} moved, run "karazhan source move NAME PATH"\n'


def test_a_git_source_whose_folder_is_gone_is_said_with_the_remedy_and_the_exit_is_1(
    home: Path,
) -> None:
    repo = repository(home, "repo", {"README.md": "# Repo\n\nwords\n"})
    assert run("source", "add", "repo").exit_code == 0
    assert run("sync").exit_code == 0
    repo.rename(home / "moved")

    result = run("sync")

    assert result.exit_code == 1
    assert result.stderr == (
        f"karazhan: skipped repo: {reason_for_missing(repo)}\n" + moved_hint("repo")
    )
    assert "install git" not in result.stderr
    assert json.loads(run("status", "--json").stdout)["documents"] == 1


@pytest.mark.parametrize("flags", [[], ["--dry-run"], ["--json"], ["--dry-run", "--json"]])
def test_a_source_that_could_not_be_read_fails_the_sync_after_the_others_are_read(
    home: Path, flags: list[str]
) -> None:
    gone = make_source(home, "gone", {"a.md": "# A\n"})
    make_source(home, "kept", {"b.md": "# B\n"})
    gone.rename(home / "elsewhere")

    result = run("sync", *flags)

    assert result.exit_code == 1
    # The report is printed all the same, and the source after the missing one was read.
    if "--json" in flags:
        assert result.stderr == ""
        document = json.loads(result.stdout)
        assert [(s["name"], s["added"]) for s in document["sources"]] == [("gone", 0), ("kept", 1)]
    else:
        assert result.stdout.splitlines()[2].split()[:2] == ["kept", "1"]
        assert moved_hint("gone") in result.stderr
    documents = json.loads(run("status", "--json").stdout)["documents"]
    assert documents == (0 if "--dry-run" in flags else 1)


def test_every_source_skipped_whole_is_said_with_the_remedy(home: Path) -> None:
    # The folder is still there: what is said holds only if it moved.
    repo = repository(home, "repo", {"README.md": "# Repo\n"})
    assert run("source", "add", "repo").exit_code == 0
    remove_git_folder(repo)

    result = run("sync")

    assert result.exit_code == 1
    assert result.stderr == (
        "karazhan: skipped repo: no longer the top of a git work tree\n" + moved_hint("repo")
    )


def test_the_remedy_spells_out_a_control_character_of_the_name(home: Path) -> None:
    root = home / "plain"
    write_files(root, {"a.md": "# A\n"})
    assert run("source", "add", "plain", "--name", "a\x1bb").exit_code == 0
    root.rename(home / "elsewhere")

    result = run("sync")

    assert moved_hint("a\\x1bb") in result.stderr


def test_the_report_is_not_ok_only_when_a_whole_source_was_not_read(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path, files={"a.md": "# A\n", "dump.txt": b"a\x00b"})
    report = tower.sync()
    assert (report.skipped, report.ok) == (1, True)

    root.rename(tmp_path / "elsewhere")

    assert not tower.sync().ok
    assert not tower.sync(dry_run=True).ok


def test_a_git_failure_in_a_source_is_git_s_last_line_and_the_exit_is_1(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = repository(home, "repo", {"README.md": "# Repo\n\nwords\n"})
    assert run("source", "add", "repo").exit_code == 0
    remedy = f"git config --global --add safe.directory {repo}"
    stderr = f"fatal: detected dubious ownership in repository at '{repo}'\n{remedy}\n"
    monkeypatch.setattr(
        _sources,
        "_git",
        lambda root, *arguments: subprocess.CompletedProcess(["git"], 128, b"", stderr.encode()),
    )

    result = run("sync")

    assert result.exit_code == 1
    assert result.stderr == f"karazhan: git failed in the source {repo}: {remedy}\n"
    assert "no longer the top" not in result.stderr
    assert result.exception is None or isinstance(result.exception, SystemExit)


def test_a_binary_file_is_one_clean_line_and_the_exit_is_0(home: Path) -> None:
    make_source(home, "docs", {"a.md": "# A\n", "dump.txt": b"abc\x00def"})

    result = run("sync")

    one_line(
        result,
        "karazhan: skipped docs/dump.txt: looks like a binary file: a NUL byte in the first 8 KiB",
    )


def test_the_skips_of_a_source_are_listed_in_json_and_leave_standard_error_empty(
    home: Path,
) -> None:
    make_source(home, "docs", {"dump.txt": b"abc\x00def"})

    result = run("sync", "--json")

    assert result.exit_code == 0
    assert result.stderr == ""
    [source] = json.loads(result.stdout)["sources"]
    assert source["skipped"] == [
        {
            "path": "dump.txt",
            "reason": "binary",
            "detail": "looks like a binary file: a NUL byte in the first 8 KiB",
        }
    ]


def test_a_name_that_is_not_utf8_is_one_skip_line_and_the_exit_is_0(home: Path) -> None:
    root = make_source(home, "docs", {"a.md": SECTIONS})
    make_undecodable(root, b"bad\xff.md")
    skip = "karazhan: skipped docs/bad\\udcff.md: the file name is not valid UTF-8\n"

    planned = run("sync", "--dry-run")
    done = run("sync")

    for result in (planned, done):
        assert result.exit_code == 0
        assert skip in result.stderr
        assert result.stdout.splitlines()[1].split()[:7] == ["docs", "1", "0", "0", "0", "0", "1"]
    assert json.loads(run("status", "--json").stdout)["documents"] == 1
    document = json.loads(run("sync", "--json").stdout)
    assert document["sources"][0]["skipped"] == [
        {
            "path": "bad\\udcff.md",
            "reason": "unreadable",
            "detail": "the file name is not valid UTF-8",
        }
    ]


def test_a_dry_run_says_so_on_standard_error_and_writes_nothing(home: Path) -> None:
    make_source(home, "docs", {"a.md": SECTIONS})
    database = home / ".karazhan" / "tower.db"
    before = database.read_bytes()

    result = run("sync", "--dry-run")

    assert result.exit_code == 0
    assert result.stderr == "karazhan: dry run: nothing was written\n"
    counts_row = result.stdout.splitlines()[1].split()[:9]
    assert counts_row == ["docs", "1", "0", "0", "0", "0", "0", "0", "3"]
    assert database.read_bytes() == before
    assert json.loads(run("status", "--json").stdout)["documents"] == 0


def test_a_dry_run_in_json_has_the_flag_and_no_note(home: Path) -> None:
    make_source(home, "docs", {"a.md": SECTIONS})

    result = run("sync", "--dry-run", "--json")

    assert result.stderr == ""
    document = json.loads(result.stdout)
    assert (document["dry_run"], document["totals"]["added"]) == (True, 1)


def test_a_dry_run_lists_the_skips_before_it_says_nothing_was_written(home: Path) -> None:
    make_source(home, "docs", {"dump.txt": b"abc\x00def"})

    result = run("sync", "--dry-run")

    assert result.stderr.splitlines() == [
        "karazhan: skipped docs/dump.txt: looks like a binary file: a NUL byte in the first 8 KiB",
        "karazhan: dry run: nothing was written",
    ]


# A heading, a line and a block that each hold a secret: on lines 1 and 3, and from line 5 to 10,
# where the marker of the block takes the first line after its BEGIN line.
SECRET_NOTES = f"# Notes on {AWS}\n\nThe key is {AWS} for now.\n\n{key_block()}\n\nThe end.\n"
REDACTED_NOTES = (
    "# Notes on [REDACTED:aws-access-token]\n\nThe key is [REDACTED:aws-access-token] for now.\n\n"
    f"{BEGIN}\n[REDACTED:private-key]\n\n\n\n{END}\n\nThe end.\n"
)
SECRET_FINDINGS = [
    Redaction("a.md", "aws-access-token", 1),
    Redaction("a.md", "aws-access-token", 3),
    Redaction("a.md", "private-key", 6),
]


def test_a_sync_stores_the_text_with_its_secrets_replaced_and_every_line_where_it_was(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, files={"a.md": SECRET_NOTES})

    only(tower.sync())

    [(title, texts)] = rows(
        tower,
        "SELECT d.title, group_concat(p.text, '|') FROM documents d JOIN passages p"
        " ON p.document_id = d.id",
    )
    assert title == "Notes on [REDACTED:aws-access-token]"
    assert texts == REDACTED_NOTES.rstrip("\n")
    [(first, last)] = rows(tower, "SELECT min(start_line), max(end_line) FROM passages")
    assert (first, last) == (1, SECRET_NOTES.count("\n"))  # the last line is where it was
    stored = tower.path.read_bytes()
    assert not any(secret.encode() in stored for secret in [AWS, *BODY])
    assert rows(tower, "SELECT heading_path FROM passages WHERE ordinal = 0") == [
        ('["Notes on [REDACTED:aws-access-token]"]',)
    ]


def test_a_rules_allowlist_of_paths_is_given_the_documents_path_in_its_source(
    tower: Tower, tmp_path: Path
) -> None:
    allowed = "node/@octokit/auth-token/README.md"  # where gitleaks expects a sample token
    add_source(tower, tmp_path, files={allowed: f"{GITHUB}\n", "other/README.md": f"{GITHUB}\n"})

    found = only(tower.sync())

    assert list(found.redactions) == [Redaction("other/README.md", "github-pat", 1)]


def test_a_sync_counts_each_redaction_and_names_its_rule_and_line_but_never_the_secret(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, files={"a.md": SECRET_NOTES, "b.md": f"# B\n\n{GITHUB}\n"})

    report = tower.sync()

    found = only(report)
    assert (found.redacted, report.redacted) == (4, 4)
    assert list(found.redactions) == [*SECRET_FINDINGS, Redaction("b.md", "github-pat", 3)]
    document = json.loads(json.dumps(report.to_dict()))
    assert document["totals"]["redacted"] == document["sources"][0]["redacted"] == 4
    assert document["sources"][0]["redactions"] == [
        {"path": "a.md", "rule": "aws-access-token", "line": 1},
        {"path": "a.md", "rule": "aws-access-token", "line": 3},
        {"path": "a.md", "rule": "private-key", "line": 6},
        {"path": "b.md", "rule": "github-pat", "line": 3},
    ]
    assert not any(secret in json.dumps(document) for secret in [AWS, GITHUB, *BODY])


def test_a_document_that_is_not_read_again_adds_nothing_to_the_count(
    tower: Tower, tmp_path: Path
) -> None:
    root = add_source(tower, tmp_path, files={"a.md": SECRET_NOTES})
    settle(root, "a.md")
    tower.sync()

    second = only(tower.sync())

    assert (second.unchanged, second.redacted, second.redactions) == (1, 0, ())


def test_a_dry_run_counts_what_it_would_redact_and_writes_nothing(
    tower: Tower, tmp_path: Path
) -> None:
    add_source(tower, tmp_path, files={"a.md": SECRET_NOTES})

    dry = only(tower.sync(dry_run=True))

    assert (dry.redacted, list(dry.redactions)) == (3, SECRET_FINDINGS)
    assert rows(tower, "SELECT count(*) FROM documents") == [(0,)]
    assert only(tower.sync()).redactions == dry.redactions


def test_a_change_to_the_ruleset_makes_every_document_stale_and_a_sync_redacts_it_again(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = add_source(tower, tmp_path, files={"a.md": SECRET_NOTES, "b.txt": "text\n"})
    settle(root, "a.md", "b.txt")
    tower.sync()
    assert tower.status().stale_documents == 0
    monkeypatch.setattr(_curator, "REDACTION_VERSION", "next+2")
    monkeypatch.setattr(_curator, "RULESET", {"ruleset": "next", "karazhan": 2})

    assert tower.status().stale_documents == 2
    report = only(tower.sync())

    assert counts(report) == (0, 2, 0, 0, 0)
    assert report.redacted == 3
    assert tower.status().stale_documents == 0
    assert tower.status().fingerprint["redaction"] == {"ruleset": "next", "karazhan": 2}
    assert rows(tower, "SELECT DISTINCT redaction_version FROM documents") == [("next+2",)]


def test_a_document_stored_before_redaction_is_read_again_and_its_secrets_leave_the_file(
    tower: Tower, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = add_source(tower, tmp_path, files={"a.md": SECRET_NOTES})
    settle(root, "a.md")
    with monkeypatch.context() as before:  # the tower of the phase before this one
        before.setattr(_curator, "redact", lambda text, path: (text, []))
        tower.sync()
    with closing(sqlite3.connect(tower.path)) as raw:
        raw.execute("UPDATE documents SET redaction_version = ''")
        raw.commit()
    assert AWS.encode() in tower.path.read_bytes()
    assert tower.status().stale_documents == 1

    report = only(tower.sync())

    assert (counts(report), report.redacted) == ((0, 1, 0, 0, 0), 3)
    assert tower.status().stale_documents == 0
    assert not any(secret.encode() in tower.path.read_bytes() for secret in [AWS, *BODY])
    assert rows(tower, "SELECT DISTINCT redaction_version FROM documents") == [
        ("gitleaks-8.30.1+1",)
    ]


def test_sync_has_a_redacted_column_between_skipped_and_passages(home: Path) -> None:
    make_source(home, "docs", {"a.md": SECRET_NOTES, "b.md": "# B\n\nb\n"})

    result = run("sync")

    assert (result.exit_code, result.stderr) == (0, "")
    header, row, total = [line.split() for line in result.stdout.splitlines()]
    assert header[5:9] == ["unchanged", "skipped", "redacted", "passages"]
    assert row[:9] == ["docs", "2", "0", "0", "0", "0", "0", "3", "2"]
    assert total[:9] == ["total", "2", "0", "0", "0", "0", "0", "3", "2"]


def test_sync_json_lists_the_redactions_and_stays_quiet_on_standard_error(home: Path) -> None:
    make_source(home, "docs", {"a.md": SECRET_NOTES})

    result = run("sync", "--json", "--verbose")

    assert result.stderr == ""
    document = json.loads(result.stdout)
    assert document["totals"]["redacted"] == document["sources"][0]["redacted"] == 3
    assert document["sources"][0]["redactions"][2] == {
        "path": "a.md",
        "rule": "private-key",
        "line": 6,
    }
    assert AWS not in result.stdout


def test_verbose_sync_says_on_standard_error_which_documents_were_redacted_and_by_which_rules(
    home: Path,
) -> None:
    make_source(home, "docs", {"a.md": SECRET_NOTES, "sub/c.txt": f"x {GITHUB}\n", "b.md": "# B\n"})

    verbose = run("sync", "--verbose")
    quiet = run("sync", "--dry-run")

    assert verbose.stderr.splitlines() == [
        "karazhan: redacted 3 in docs/a.md (aws-access-token, private-key)",
        "karazhan: redacted 1 in docs/sub/c.txt (github-pat)",
    ]
    assert quiet.stderr == "karazhan: dry run: nothing was written\n"
    assert AWS not in verbose.stdout + verbose.stderr
