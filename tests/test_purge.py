"""``purge``: what it selects, what it asks, and that the removed text is gone from the file."""

import json
import sqlite3  # noqa: TID251 - reads the rows and the free pages the API does not return
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, cast

import click
import pytest
from click.testing import CliRunner, Result

import karazhan
from karazhan import (
    KarazhanError,
    PurgeReport,
    SourceNotFoundError,
    Tower,
    TowerBusyError,
    _moroes,
)
from karazhan._cli import main
from tests._git import write_files
from tests._towers import old_tower

# Runtime-assembled, so that no file of this repository holds them: a marker is unique per document.
FILLER = "\n".join(f"line {number} of filler text that fills the page" for number in range(300))
ALPHA = "al" + "pha-marker-" + "7f3a9c"
BETA = "be" + "ta-marker-" + "2d81e0"
GAMMA = "ga" + "mma-marker-" + "c45b17"
FILES = {
    "intro.md": f"# Intro\n\nThe first document holds {ALPHA} and nothing else.\n\n{FILLER}\n",
    "guides/setup.md": f"# Setup\n\nThe guide holds {BETA} here.\n\n{FILLER}\n",
    "guides/deep/more.md": f"# More\n\nDeeper guide, {GAMMA} too, 100% sure.\n",
    "notes.txt": "plain notes, 100x as many\n",
}
PROMPT = (
    'karazhan: purge 3 documents ({passages}) from source "docs"? This cannot be undone. [y/N]: '
)


@pytest.fixture(params=["delete", "wal"])
def journal(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Both journal modes a tower supports: every test of the file runs in each."""
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", request.param)
    return str(request.param)


@pytest.fixture
def home(tmp_path: Path, journal: str) -> Path:
    """A synced tower in ``home/tower`` with the source ``docs`` and, apart, ``other``."""
    root = tmp_path / "tower"
    root.mkdir()
    with Tower.create(root) as tower:
        for name, files in (("docs", FILES), ("other", {"guides/other.md": f"# O\n\n{ALPHA}\n"})):
            write_files(tmp_path / name, files)
            tower.add_source(tmp_path / name, name=name)
        tower.sync()
    return tmp_path


@pytest.fixture
def tower(home: Path) -> Iterator[Tower]:
    with Tower.open(home / "tower") as opened:
        yield opened


def rows(tower: Tower, sql: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(tower.path)) as raw:
        return raw.execute(sql).fetchall()


def documents(tower: Tower) -> list[str]:
    found = rows(
        tower,
        "SELECT s.name || '/' || d.path FROM documents d JOIN sources s ON s.id = d.source_id",
    )
    return sorted(str(row[0]) for row in found)


def tower_files(tower: Tower) -> dict[str, bytes]:
    """The tower file and its log or journal, by name; the shared-memory index holds no text."""
    return {
        path.name: path.read_bytes()
        for path in tower.path.parent.iterdir()
        if path.name.startswith("tower.db") and not path.name.endswith("-shm")
    }


def run(home: Path, *args: str, input_: str | None = None) -> Result:
    return CliRunner().invoke(main, ["purge", "--tower", str(home / "tower"), *args], input=input_)


def passages_text(count: int) -> str:
    return f"{count} passage{'' if count == 1 else 's'}"


def test_the_report_is_public_and_its_document_is_versioned() -> None:
    assert {"PurgeReport", "PurgedDocument"} <= set(karazhan.__all__)
    report = PurgeReport(False, ("docs",), (), 0)

    assert report.to_dict() == {
        "schema_version": 1,
        "dry_run": False,
        "sources": ["docs"],
        "documents": [],
        "passages": 0,
    }


def test_a_source_alone_goes_with_everything_it_holds(tower: Tower) -> None:
    report = tower.purge(source="docs")

    assert report.sources == ("docs",)
    assert [(d.source, d.path) for d in report.documents] == [
        ("docs", "guides/deep/more.md"),
        ("docs", "guides/setup.md"),
        ("docs", "intro.md"),
        ("docs", "notes.txt"),
    ]
    assert report.passages > 4
    assert [s.name for s in tower.sources()] == ["other"]
    assert documents(tower) == ["other/guides/other.md"]
    assert rows(tower, "SELECT count(*) FROM passages WHERE text LIKE '%filler%'") == [(0,)]


def test_a_source_that_holds_nothing_is_removed_all_the_same(tower: Tower, tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    tower.add_source(tmp_path / "empty")

    report = tower.purge(source="empty")

    assert (report.sources, report.documents, report.passages) == (("empty",), (), 0)
    assert [s.name for s in tower.sources()] == ["docs", "other"]


def test_a_path_glob_matches_the_path_in_the_source_in_every_source(tower: Tower) -> None:
    report = tower.purge(path="guides/*.md")

    # fnmatch's * also crosses a /, so the deeper document goes too
    assert [(d.source, d.path) for d in report.documents] == [
        ("docs", "guides/deep/more.md"),
        ("docs", "guides/setup.md"),
        ("other", "guides/other.md"),
    ]
    assert report.sources == ("docs", "other")
    assert documents(tower) == ["docs/intro.md", "docs/notes.txt"]
    assert [s.name for s in tower.sources()] == ["docs", "other"]


def test_a_path_glob_is_case_sensitive_and_matches_the_whole_path(tower: Tower) -> None:
    assert tower.purge(path="GUIDES/*", dry_run=True).documents == ()
    assert tower.purge(path="setup.md", dry_run=True).documents == ()
    assert [d.path for d in tower.purge(path="*/setup.md", dry_run=True).documents] == [
        "guides/setup.md"
    ]


def test_a_source_narrows_a_path(tower: Tower) -> None:
    report = tower.purge(source="other", path="guides/*")

    assert [(d.source, d.path) for d in report.documents] == [("other", "guides/other.md")]
    assert report.sources == ("other",)
    assert len(documents(tower)) == 4
    assert [s.name for s in tower.sources()] == ["docs", "other"]


def test_a_text_removes_every_whole_document_with_a_passage_that_holds_it(tower: Tower) -> None:
    report = tower.purge(text=ALPHA)

    assert [(d.source, d.path) for d in report.documents] == [
        ("docs", "intro.md"),
        ("other", "guides/other.md"),
    ]
    # the whole document, not the passage: the filler of intro.md is gone too
    assert rows(tower, "SELECT count(*) FROM passages WHERE text LIKE '%line 5 of%'") == [(1,)]
    assert documents(tower) == [
        "docs/guides/deep/more.md",
        "docs/guides/setup.md",
        "docs/notes.txt",
    ]


def test_a_text_is_literal_and_case_sensitive(tower: Tower) -> None:
    assert tower.purge(text=ALPHA.upper(), dry_run=True).documents == ()
    # % and _ are not wildcards, and the whole text must be there
    assert [d.path for d in tower.purge(text="100%", dry_run=True).documents] == [
        "guides/deep/more.md"
    ]
    assert tower.purge(text="100_", dry_run=True).documents == ()
    assert [d.path for d in tower.purge(text="%", dry_run=True).documents] == [
        "guides/deep/more.md"
    ]
    assert [d.path for d in tower.purge(text="100x", dry_run=True).documents] == ["notes.txt"]


def test_a_source_narrows_a_text(tower: Tower) -> None:
    report = tower.purge(source="docs", text=ALPHA)

    assert [(d.source, d.path) for d in report.documents] == [("docs", "intro.md")]
    assert "other/guides/other.md" in documents(tower)


def test_a_text_that_is_only_in_a_file_path_matches_nothing(tower: Tower) -> None:
    assert tower.purge(text="notes.txt", dry_run=True).documents == ()


# The markers of the titles and headings, assembled like the others: no passage text holds them.
IN_TITLE = "ti" + "tle-marker-" + "91be04"
IN_HEADING = "he" + "ading_marker_" + "5ac7d2"
TITLED = {
    "page.html": f"<title>Plan {IN_TITLE}</title><p>Body.</p>",
    "empty.html": f"<html><head><title>Empty {IN_TITLE}</title></head><body></body></html>",
    "note.md": f"---\ntitle: Note {IN_TITLE}\n---\n\nThe body of the note.\n",
    # The name of a definition is in the heading path of its docstring and in no passage text.
    "store.py": f'class Store:\n    def {IN_HEADING}(self):\n        """Do the work."""\n',
    "kept.md": "# Kept\n\nNothing of note.\n",
}


@pytest.fixture
def titled(tower: Tower, home: Path) -> Tower:
    write_files(home / "titled", TITLED)
    tower.add_source(home / "titled", name="titled")
    tower.sync(["titled"])
    return tower


def matched(tower: Tower, text: str) -> list[str]:
    return [d.path for d in tower.purge(text=text, dry_run=True).documents]


def test_a_text_in_a_title_removes_the_document_passages_or_none(titled: Tower) -> None:
    assert matched(titled, IN_TITLE) == ["empty.html", "note.md", "page.html"]


def test_a_text_in_one_heading_removes_the_document(titled: Tower) -> None:
    assert not any(IN_HEADING in str(text) for (text,) in rows(titled, "SELECT text FROM passages"))

    assert matched(titled, IN_HEADING) == ["store.py"]
    # one heading has to hold all of it: the class and the method are two
    assert matched(titled, f"Store.{IN_HEADING}") == []


def test_a_text_is_not_matched_against_the_syntax_or_the_escapes_of_the_heading_path(
    tower: Tower, home: Path
) -> None:
    # Stored as JSON, the path below reads ["Say \"hi\"", "C:\\temp"].
    write_files(home / "quoted", {"q.md": '# Say "hi"\n\n## C:\\temp\n\nBody.\n'})
    tower.add_source(home / "quoted", name="quoted")
    tower.sync(["quoted"])
    assert rows(tower, "SELECT heading_path FROM passages WHERE heading_path LIKE '%hi%'") != []

    for text in ('["Say', '\\"hi', '", "C', "C:\\\\temp"):
        assert tower.purge(source="quoted", text=text, dry_run=True).documents == (), text
    for text in ('Say "hi"', "C:\\temp"):
        assert tower.purge(source="quoted", text=text, dry_run=True).documents != (), text


def test_a_text_is_not_matched_against_the_path_of_a_document_with_a_title(
    tower: Tower, home: Path
) -> None:
    write_files(
        home / "paths",
        {"secret-folder/secret-name.md": "# A title\n\nBody.\n", "plain-name.txt": "Body.\n"},
    )
    tower.add_source(home / "paths", name="paths")
    tower.sync(["paths"])

    assert matched(tower, "secret-") == []
    # A document that names no title has its file name as its title, so that does match.
    assert matched(tower, "plain-name") == ["plain-name.txt"]


def test_a_purged_title_is_gone_from_the_file(titled: Tower) -> None:
    marker = IN_TITLE.encode()
    assert any(marker in data for data in tower_files(titled).values())

    titled.purge(text=IN_TITLE)

    files = tower_files(titled)
    assert not any(marker in data for data in files.values()), sorted(files)
    assert "titled/kept.md" in documents(titled)


def test_an_unknown_source_fails_before_anything_is_written(tower: Tower) -> None:
    before = documents(tower)

    for arguments in ({"source": "nope"}, {"source": "nope", "path": "*"}):
        with pytest.raises(SourceNotFoundError, match="no source named 'nope'"):
            tower.purge(**arguments)  # type: ignore[arg-type]

    assert documents(tower) == before


@pytest.mark.parametrize(
    "arguments",
    [{}, {"path": "*", "text": "x"}, {"path": ""}, {"text": ""}, {"source": "docs", "text": ""}],
)
def test_arguments_that_do_not_make_a_selection_are_a_value_error(
    tower: Tower, arguments: dict[str, Any]
) -> None:
    with pytest.raises(ValueError, match="purge"):
        tower.purge(**arguments)

    assert len(documents(tower)) == 5


def test_a_text_that_is_not_utf8_is_an_error_not_a_crash(tower: Tower) -> None:
    with pytest.raises(KarazhanError, match="not valid UTF-8"):
        tower.purge(text="\udcff")


def test_nothing_that_matches_writes_nothing(tower: Tower) -> None:
    before = tower_files(tower)

    report = tower.purge(text="no such text anywhere")

    assert (report.dry_run, report.sources, report.documents, report.passages) == (
        False,
        (),
        (),
        0,
    )
    assert tower_files(tower) == before


def test_a_dry_run_reports_the_same_and_writes_nothing(tower: Tower) -> None:
    before = tower_files(tower)

    planned = tower.purge(text=BETA, dry_run=True)

    assert planned.dry_run is True
    assert [(d.source, d.path) for d in planned.documents] == [("docs", "guides/setup.md")]
    assert tower_files(tower) == before
    assert tower.purge(text=BETA).documents == planned.documents


def test_the_answer_is_for_the_documents_it_was_asked_about(tower: Tower) -> None:
    plan = tower.purge(path="guides/*", dry_run=True)
    tower.purge(source="other")  # a document of the plan goes before the answer comes

    with pytest.raises(KarazhanError, match="the tower changed while waiting"):
        tower._purge(None, "guides/*", None, dry_run=False, confirmed=plan)

    assert len(documents(tower)) == 4


def test_what_was_purged_is_gone_from_the_file_and_the_log(tower: Tower) -> None:
    marker = ALPHA.encode()
    assert any(marker in data for data in tower_files(tower).values())
    size_before = tower.path.stat().st_size

    tower.purge(text=ALPHA)

    files = tower_files(tower)
    assert not any(marker in data for data in files.values()), sorted(files)
    assert not any(name.endswith("-journal") for name in files)
    assert files.get("tower.db-wal", b"") == b""
    assert tower.path.stat().st_size < size_before
    assert rows(tower, "PRAGMA freelist_count") == [(0,)]
    # what was kept is still there
    assert BETA.encode() in files["tower.db"]


def index_blocks(tower: Tower) -> bytes:
    """The segments of the search index, where it keeps the terms of every passage."""
    return b"".join(
        cast(bytes, row[0]) for row in rows(tower, "SELECT block FROM passages_fts_data")
    )


def indexed(tower: Tower, token: str) -> int:
    """How many passages the search index finds for a word."""
    with closing(sqlite3.connect(tower.path)) as raw:
        sql = "SELECT count(*) FROM passages_fts WHERE passages_fts MATCH ?"
        return int(raw.execute(sql, (token,)).fetchone()[0])


def test_what_was_purged_is_gone_from_the_search_index_and_the_file(tower: Tower) -> None:
    token, kept = ALPHA.rsplit("-", 1)[1], BETA.rsplit("-", 1)[1]
    # The terms of the index are in its own segments, besides the copy of the text it keeps.
    assert token.encode() in index_blocks(tower)
    assert indexed(tower, token) > 0

    tower.purge(text=ALPHA)

    assert indexed(tower, token) == 0
    assert indexed(tower, kept) > 0
    assert token.encode() not in index_blocks(tower)
    files = tower_files(tower)
    assert not any(token.encode() in data for data in files.values()), sorted(files)
    assert files.get("tower.db-wal", b"") == b""


def test_a_source_purged_is_gone_from_the_file_too(tower: Tower) -> None:
    tower.purge(source="docs")

    files = tower_files(tower)
    for gone in (BETA, GAMMA, "filler text"):  # ALPHA is also in the source that stays
        assert not any(gone.encode() in data for data in files.values())
    assert files.get("tower.db-wal", b"") == b""
    assert rows(tower, "PRAGMA freelist_count") == [(0,)]


def test_the_vector_of_a_purged_passage_is_gone_from_the_file_too(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_EMBEDDING_MODEL", "hashing")
    with Tower.open(home / "tower") as tower:
        tower.sync()
        found = rows(
            tower, "SELECT p.text, v.vector FROM vectors v JOIN passages p ON p.id = v.passage_id"
        )
        [gone] = [vector for text, vector in found if GAMMA in str(text)]
        assert any(cast(bytes, gone) in data for data in tower_files(tower).values())

        tower.purge(text=GAMMA)

        files = tower_files(tower)
        assert not any(cast(bytes, gone) in data for data in files.values()), sorted(files)
        assert rows(tower, "SELECT count(*) FROM vectors") == rows(
            tower, "SELECT count(*) FROM passages"
        )


def test_a_reader_in_the_way_is_said_not_hidden(
    home: Path, journal: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if journal != "wal":
        pytest.skip("a rollback journal's reader stops the delete itself, not the scrub")
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.2)
    with Tower.open(home / "tower") as tower, closing(sqlite3.connect(tower.path)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM passages").fetchone()

        with pytest.raises(KarazhanError, match="another process is reading the tower"):
            tower.purge(text=ALPHA)

        assert [d for d in documents(tower) if d.endswith("intro.md")] == []


class RefusingVacuum:
    """A connection of the store that answers one statement (the VACUUM) as a busy tower would."""

    def __init__(self, connection: sqlite3.Connection, refused: str = "VACUUM") -> None:
        self._connection = connection
        self._refused = refused

    def execute(self, sql: str, *arguments: object) -> sqlite3.Cursor:
        if self._refused in sql:
            error = sqlite3.OperationalError("database is locked")
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise error
        return self._connection.execute(sql, *arguments)  # type: ignore[arg-type]

    def __getattr__(self, name: str) -> object:
        return getattr(self._connection, name)


def test_a_vacuum_that_is_refused_still_leaves_the_text_out_of_the_file(tower: Tower) -> None:
    # The checkpoint before the VACUUM is what clears the old pages when the VACUUM cannot run.
    refusing = RefusingVacuum(_moroes.open_tower(tower._layout))
    with (
        closing(refusing._connection),
        pytest.raises(KarazhanError, match="another process is reading the tower"),
    ):
        _moroes.purge(refusing, None, None, ALPHA, None)  # type: ignore[arg-type]

    assert not any(ALPHA.encode() in data for data in tower_files(tower).values())


@pytest.mark.parametrize("refused", ["wal_checkpoint", "VACUUM"])
def test_a_step_of_the_scrub_that_is_refused_is_finished_by_the_next_sync(
    tower: Tower, refused: str
) -> None:
    # A source, so that the sync does not read its files again.
    token = GAMMA.rsplit("-", 1)[1]
    refusing = RefusingVacuum(_moroes.open_tower(tower._layout), refused=refused)
    with (
        closing(refusing._connection),
        pytest.raises(KarazhanError, match="another process is reading the tower"),
    ):
        _moroes.purge(refusing, "docs", None, None, None)  # type: ignore[arg-type]

    # The remedy the message names: a command that writes.
    tower.sync()

    assert token.encode() not in index_blocks(tower)
    files = tower_files(tower)
    assert not any(token.encode() in data for data in files.values()), sorted(files)


def test_a_merge_of_the_index_that_is_refused_purges_nothing_and_says_so(tower: Tower) -> None:
    # The merge is in the transaction of the delete: refused, the delete is rolled back with it.
    token = ALPHA.rsplit("-", 1)[1]
    before = documents(tower)
    refusing = RefusingVacuum(_moroes.open_tower(tower._layout), refused="'optimize'")
    with (
        closing(refusing._connection),
        pytest.raises(TowerBusyError, match="nothing was purged; try again"),
    ):
        _moroes.purge(refusing, None, None, ALPHA, None)  # type: ignore[arg-type]

    assert documents(tower) == before
    assert indexed(tower, token) > 0


def test_a_removed_source_leaves_its_terms_in_the_index_until_a_purge_that_removes_something(
    tower: Tower,
) -> None:
    # A documented limit (SECURITY.md): remove_source deletes the rows, not the index's segments.
    token = GAMMA.rsplit("-", 1)[1]  # only in a document of the source
    assert token.encode() in index_blocks(tower)

    tower.remove_source("docs")

    assert indexed(tower, token) == 0
    assert token.encode() in index_blocks(tower)

    # A purge that matches nothing writes nothing, so the segments stay ...
    assert tower.purge(text="no such text anywhere").documents == ()
    assert token.encode() in index_blocks(tower)

    # ... and one that removes something merges the whole index, and clears what the source left.
    tower.purge(source="other")
    assert token.encode() not in index_blocks(tower)


def test_a_reindex_drops_the_terms_a_removed_source_left(tower: Tower) -> None:
    token = GAMMA.rsplit("-", 1)[1]  # only in a document of the source
    tower.remove_source("docs")
    assert token.encode() in index_blocks(tower)

    tower.reindex()

    assert token.encode() not in index_blocks(tower)


def test_an_export_copies_the_terms_a_removed_source_left_until_a_purge_removes_something(
    tower: Tower, tmp_path: Path
) -> None:
    # SECURITY.md: VACUUM INTO copies the index's stale segments, so the export holds them too.
    token = GAMMA.rsplit("-", 1)[1]
    tower.remove_source("docs")

    before = tmp_path / "before.db"
    tower.export(before)
    with closing(sqlite3.connect(before)) as copy:
        blocks = b"".join(row[0] for row in copy.execute("SELECT block FROM passages_fts_data"))
    assert token.encode() in blocks

    tower.purge(source="other")
    after = tmp_path / "after.db"
    tower.export(after)
    with closing(sqlite3.connect(after)) as copy:
        blocks = b"".join(row[0] for row in copy.execute("SELECT block FROM passages_fts_data"))
    assert token.encode() not in blocks


# The command line


def test_a_source_is_purged_by_name_and_counted(home: Path) -> None:
    result = run(home, "--source", "other", "--yes")

    assert (result.exit_code, result.stdout, result.stderr) == (
        0,
        "purged 1 document (1 passage) from 1 source\n",
        "",
    )


def test_a_path_purge_counts_and_says_that_the_files_will_come_back(home: Path) -> None:
    result = run(home, "--path", "guides/*.md", "--yes")

    assert result.exit_code == 0
    assert result.stdout.startswith("purged 3 documents (")
    assert result.stdout.endswith(" passages) from 2 sources\n")
    assert result.stderr == (
        "karazhan: the files are still in the source; the next sync indexes them again"
        " unless they are ignored\n"
    )


def test_a_text_purge_says_the_same_and_a_source_narrows_it(home: Path) -> None:
    result = run(home, "--source", "docs", "--text", ALPHA, "--yes")

    assert result.stdout.startswith("purged 1 document (")
    assert result.stdout.endswith(" passages) from 1 source\n")
    assert result.stderr.startswith("karazhan: the files are still in the source;")
    with Tower.open(home / "tower") as tower:
        assert "other/guides/other.md" in documents(tower)


def make_backups(home: Path, count: int, *others: str) -> None:
    """Backups as a migration leaves them in the tower's folder, and any ``others`` that are not."""
    folder = home / "tower" / ".karazhan" / "backups"
    folder.mkdir(parents=True, exist_ok=True)
    for number in range(count):
        (folder / f"tower-v1-20260101T00000{number}Z.db").write_bytes(b"a backup")
    for name in others:
        (folder / name).write_bytes(b"not a backup")


BACKUPS_NOTE = (
    "karazhan: {} in .karazhan/backups/ {} this purge and may still hold the removed text\n"
)


@pytest.mark.parametrize(
    ("count", "note"),
    [
        (1, BACKUPS_NOTE.format("1 backup", "predates")),
        (2, BACKUPS_NOTE.format("2 backups", "predate")),
        (7, BACKUPS_NOTE.format("7 backups", "predate")),
    ],
)
def test_a_purge_says_that_the_backups_made_before_it_may_still_hold_the_removed_text(
    home: Path, count: int, note: str
) -> None:
    make_backups(home, count, "notes.txt", "tower-v1.db-journal")

    result = run(home, "--source", "other", "--yes")

    assert (result.exit_code, result.stdout) == (0, "purged 1 document (1 passage) from 1 source\n")
    assert result.stderr == note


def test_the_backups_note_follows_the_one_about_the_files_in_the_source(home: Path) -> None:
    make_backups(home, 2)

    result = run(home, "--text", BETA, "--yes")

    assert result.stderr == (
        "karazhan: the files are still in the source; the next sync indexes them again"
        " unless they are ignored\n" + BACKUPS_NOTE.format("2 backups", "predate")
    )


@pytest.mark.parametrize(
    "arguments",
    [
        ["--source", "other", "--yes", "--json"],
        ["--source", "other", "--dry-run"],
        ["--text", "no such text anywhere"],
        ["--source", "docs", "--yes", "--dry-run"],
    ],
)
def test_the_backups_note_is_left_out_with_json_a_dry_run_or_nothing_removed(
    home: Path, arguments: list[str]
) -> None:
    make_backups(home, 2)

    result = run(home, *arguments)

    assert result.exit_code == 0
    assert "backup" not in result.stderr


def test_a_backups_folder_that_cannot_be_read_is_no_backups(home: Path) -> None:
    folder = home / "tower" / ".karazhan" / "backups"
    folder.write_bytes(b"a file where the folder should be")

    result = run(home, "--source", "other", "--yes")

    assert (result.exit_code, result.stderr) == (0, "")


def test_a_purge_that_matches_nothing_asks_nothing_and_says_zero(home: Path) -> None:
    result = run(home, "--text", "no such text anywhere")

    assert (result.exit_code, result.stdout, result.stderr) == (
        0,
        "purged 0 documents (0 passages) from 0 sources\n",
        "",
    )


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ([], "purge needs --source, --path or --text"),
        (["--path", "*", "--text", "x"], "--path and --text cannot be used together"),
        (["--path", ""], "--path and --text must not be empty"),
        (["--text", ""], "--path and --text must not be empty"),
    ],
)
def test_a_selection_that_is_missing_or_contradicts_itself_is_a_usage_error(
    home: Path, arguments: list[str], message: str
) -> None:
    result = run(home, *arguments)

    assert result.exit_code == 2
    assert message in result.stderr
    assert result.stdout == ""


def test_an_unknown_source_is_one_line_and_exit_1(home: Path) -> None:
    result = run(home, "--source", "nope", "--yes")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (
        "karazhan: no source named 'nope'; \"karazhan source list\" shows the sources\n"
    )


def test_without_a_terminal_and_without_yes_nothing_is_removed(home: Path) -> None:
    result = run(home, "--source", "docs")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == "karazhan: purge needs --yes when not run at a terminal\n"
    with Tower.open(home / "tower") as tower:
        assert len(documents(tower)) == 5


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("karazhan._cli._input_is_terminal", lambda: True)


@pytest.mark.parametrize("answer", ["y\n", "yes\n", "  Y \n", "YES\n"])
@pytest.mark.usefixtures("terminal")
def test_a_yes_answer_purges_and_the_question_goes_to_standard_error(
    home: Path, answer: str
) -> None:
    with Tower.open(home / "tower") as tower:
        passages = tower.purge(source="docs", dry_run=True).passages

    result = run(home, "--source", "docs", input_=answer)

    assert result.exit_code == 0
    assert result.stdout == f"purged 4 documents ({passages_text(passages)}) from 1 source\n"
    question = (
        f'karazhan: purge 4 documents ({passages_text(passages)}) from source "docs"?'
        " This cannot be undone. [y/N]: "
    )
    assert result.stderr == question  # a terminal echoes the answer; the runner does not


@pytest.mark.parametrize("answer", ["n\n", "\n", "maybe\n", "yess\n", ""])
@pytest.mark.usefixtures("terminal")
def test_any_other_answer_cancels_and_removes_nothing(home: Path, answer: str) -> None:
    result = run(home, "--source", "docs", input_=answer)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr.endswith("karazhan: purge cancelled; nothing was removed\n")
    with Tower.open(home / "tower") as tower:
        assert len(documents(tower)) == 5


@pytest.mark.usefixtures("terminal")
def test_the_question_for_several_sources_counts_them(home: Path) -> None:
    result = run(home, "--path", "guides/*", input_="n\n")

    assert result.stderr.startswith("karazhan: purge 3 documents (")
    assert ") from 2 sources? This cannot be undone. [y/N]: " in result.stderr


@pytest.mark.usefixtures("terminal")
def test_the_question_for_one_document_is_singular(home: Path) -> None:
    result = run(home, "--text", BETA, input_="n\n")

    assert result.stderr.startswith("karazhan: purge 1 document (")
    assert ') from source "docs"? This cannot be undone. [y/N]: ' in result.stderr


@pytest.mark.usefixtures("terminal")
def test_yes_asks_nothing(home: Path) -> None:
    result = run(home, "--source", "other", "--yes")

    assert result.exit_code == 0
    assert "[y/N]" not in result.stderr


@pytest.mark.usefixtures("terminal")
def test_the_question_leaves_standard_output_to_the_result(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def prompt(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("click.prompt writes a space to standard output before click 8.4")

    # The runner stands in for input() and so hides that write: the test forbids the call itself.
    monkeypatch.setattr(click, "prompt", prompt)

    result = run(home, "--source", "other", input_="y\n")

    assert result.exit_code == 0
    assert result.stdout == "purged 1 document (1 passage) from 1 source\n"
    assert result.stderr.endswith("[y/N]: ")


@pytest.mark.usefixtures("terminal")
def test_yes_does_not_hold_the_selection_to_a_plan_nobody_confirmed(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Tower._purge
    seen: list[PurgeReport | None] = []

    def spy(self: Tower, *args: object, confirmed: PurgeReport | None, **kwargs: object) -> object:
        if not kwargs["dry_run"]:  # the plan's own dry run is no purge
            seen.append(confirmed)
        return real(self, *args, confirmed=confirmed, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Tower, "_purge", spy)

    assert run(home, "--source", "other", "--yes").exit_code == 0
    assert run(home, "--source", "docs", input_="y\n").exit_code == 0
    assert seen[0] is None
    assert seen[1] is not None


@pytest.mark.usefixtures("terminal")
def test_an_answer_for_documents_that_changed_in_the_meantime_removes_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def another_writer(_plan: PurgeReport) -> None:
        with Tower.open(home / "tower") as tower:
            tower.purge(source="other")

    monkeypatch.setattr("karazhan._cli._confirm_purge", another_writer)

    result = run(home, "--path", "guides/*")

    assert result.exit_code == 1
    assert result.stderr == (
        "karazhan: the tower changed while waiting for the answer; nothing was purged,"
        " run it again\n"
    )
    with Tower.open(home / "tower") as tower:
        assert len(documents(tower)) == 4


def test_a_dry_run_lists_the_documents_asks_nothing_and_writes_nothing(home: Path) -> None:
    with Tower.open(home / "tower") as tower:
        before = tower_files(tower)

    result = run(home, "--path", "guides/*", "--dry-run")

    assert result.exit_code == 0
    lines = result.stdout.splitlines()
    assert lines[:3] == [
        "docs/guides/deep/more.md",
        "docs/guides/setup.md",
        "other/guides/other.md",
    ]
    assert lines[3].startswith("would purge 3 documents (")
    assert lines[3].endswith(" passages) from 2 sources")
    assert result.stderr == "karazhan: dry run: nothing was written\n"
    with Tower.open(home / "tower") as tower:
        assert tower_files(tower) == before


def test_json_is_the_report_alone_and_the_question_still_goes_to_standard_error(
    home: Path, terminal: None
) -> None:
    with Tower.open(home / "tower") as tower:
        passages = tower.purge(text=BETA, dry_run=True).passages
    result = run(home, "--text", BETA, "--json", input_="y\n")

    document = json.loads(result.stdout)
    assert document["schema_version"] == 1
    assert document["dry_run"] is False
    assert document["sources"] == ["docs"]
    assert document["documents"] == [{"source": "docs", "path": "guides/setup.md"}]
    assert document["passages"] == passages > 1
    assert result.stderr.endswith("[y/N]: ")


def test_a_json_dry_run_is_marked_as_one(home: Path) -> None:
    result = run(home, "--source", "other", "--dry-run", "--json")

    document = json.loads(result.stdout)
    assert document["dry_run"] is True
    assert document["documents"] == [{"source": "other", "path": "guides/other.md"}]
    assert result.stderr == ""


def test_a_purge_that_matches_nothing_is_json_too(home: Path) -> None:
    document = json.loads(run(home, "--text", "no such text anywhere", "--json").stdout)

    assert (document["dry_run"], document["sources"], document["documents"]) == (False, [], [])
    assert document["passages"] == 0


def test_the_scrub_is_the_same_through_the_command_line(home: Path) -> None:
    run(home, "--text", ALPHA, "--yes")

    with Tower.open(home / "tower") as tower:
        files = tower_files(tower)
    assert not any(ALPHA.encode() in data for data in files.values())
    assert files.get("tower.db-wal", b"") == b""


def test_an_older_tower_needs_a_migration_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_tower(tmp_path, monkeypatch)

    result = CliRunner().invoke(
        main, ["purge", "--tower", str(tmp_path), "--source", "docs", "--yes"]
    )

    assert result.exit_code == 3
    assert 'run "karazhan migrate"' in result.stderr
