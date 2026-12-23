"""``source move``, which follows a moved folder, and the warning for overlapping sources."""

import json
import logging
import os
import shutil
import sqlite3  # noqa: TID251 - reads the rows the API does not return
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from karazhan import KarazhanError, SourceNotFoundError, Tower, TowerBusyError, _moroes
from karazhan._cli import main
from tests._git import git, remove_git_folder, repository, settle, write_files
from tests._towers import make_undecodable, writing

FILES = {"a.md": "# A\n\nalpha words\n", "sub/b.txt": "beta words\n"}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A tower, the current directory, in rollback-journal mode."""
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    monkeypatch.chdir(tmp_path)
    Tower.create(tmp_path).close()
    return tmp_path.resolve()


@pytest.fixture
def tower(home: Path) -> Iterator[Tower]:
    with Tower.open(home) as opened:
        yield opened


def run(*args: str) -> Result:
    return CliRunner().invoke(main, list(args))


def synced(tower: Tower, root: Path, files: dict[str, str] = FILES) -> Path:
    """A synced source of files that look old, so a second sync would trust their stat data."""
    write_files(root, files)
    settle(root, *files)
    tower.add_source(root)
    tower.sync()
    return root


def rows(tower: Tower, sql: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(tower.path)) as raw:
        return raw.execute(sql).fetchall()


def passages(tower: Tower) -> list[tuple[object, ...]]:
    return rows(tower, "SELECT id, document_id, text FROM passages ORDER BY id")


def test_a_moved_source_keeps_its_passages_and_every_document_is_unchanged(
    tower: Tower, home: Path
) -> None:
    root = synced(tower, home / "docs")
    before, info = passages(tower), tower.sources()[0]
    new = home / "new place"
    root.rename(new)

    moved = tower.move_source("docs", new)

    assert moved.location == new
    assert (moved.name, moved.kind, moved.documents, moved.passages) == ("docs", "directory", 2, 2)
    assert (moved.added_at, moved.synced_at) == (info.added_at, info.synced_at)
    assert tower.sources() == [moved]
    report = tower.sync()
    assert (report.unchanged, report.added, report.changed, report.removed) == (2, 0, 0, 0)
    assert passages(tower) == before
    assert tower.sync().unchanged == 2


def test_other_content_of_the_same_size_and_time_is_read_after_a_move(
    tower: Tower, home: Path
) -> None:
    synced(tower, home / "docs")
    other = home / "other"
    write_files(other, {**FILES, "a.md": "# A\n\nomega words\n"})  # as long as the old text
    settle(other, *FILES)
    assert (other / "a.md").stat().st_size == (home / "docs" / "a.md").stat().st_size

    tower.move_source("docs", other)

    dry = tower.sync(dry_run=True)
    report = tower.sync()
    assert (dry.changed, dry.unchanged) == (report.changed, report.unchanged) == (1, 1)
    assert [hit.path for hit in tower.search("omega")] == ["a.md"]


def test_a_git_source_moves_to_another_work_tree_and_keeps_its_kind(
    tower: Tower, home: Path
) -> None:
    root = repository(home, "repo", {"README.md": "# Repo\n\nwords\n"})
    tower.add_source(root)
    tower.sync()
    revision = tower.sources()[0].revision
    new = home / "clone"
    shutil.copytree(root, new)

    moved = tower.move_source("repo", new)

    assert (moved.kind, moved.location, moved.revision) == ("git", new, revision)
    report = tower.sync()
    assert (report.unchanged, report.changed, report.added, report.removed) == (1, 0, 0, 0)


def test_a_folder_that_does_not_fit_the_kind_of_the_source_is_refused(
    tower: Tower, home: Path
) -> None:
    root = repository(home, "repo", {"README.md": "# Repo\n"})
    tower.add_source(root)
    plain = home / "plain"
    plain.mkdir()

    with pytest.raises(KarazhanError) as failure:
        tower.move_source("repo", plain)

    assert str(failure.value) == (
        f"{plain} is not the top level of a git work tree (git must be installed),"
        " which the git source 'repo' needs"
    )
    assert tower.sources()[0].location == root.resolve()


def test_a_directory_source_stays_one_when_its_new_folder_is_a_work_tree(
    tower: Tower, home: Path
) -> None:
    synced(tower, home / "docs")
    new = repository(home, "repo", {"a.md": "# A\n"})

    assert tower.move_source("docs", new).kind == "directory"


def test_an_unknown_name_is_an_error(tower: Tower, home: Path) -> None:
    with pytest.raises(SourceNotFoundError, match="no source named 'nothing'"):
        tower.move_source("nothing", home)


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("missing", "does not exist"),
        ("docs/a.md", "is not a directory"),
        ("wiki", "is already the source 'wiki'"),
        ("docs", "is already the source 'docs'"),
    ],
)
def test_a_path_that_cannot_be_the_location_changes_nothing(
    tower: Tower, home: Path, path: str, message: str
) -> None:
    synced(tower, home / "docs")
    synced(tower, home / "wiki", {"w.md": "# W\n"})
    before = tower.sources()
    times = "SELECT modified_ns FROM documents"
    stored = rows(tower, times)

    with pytest.raises(KarazhanError, match=message):
        tower.move_source("docs", home / path)

    assert tower.sources() == before
    assert rows(tower, times) == stored


def test_a_path_that_is_not_utf8_is_refused(tower: Tower, home: Path) -> None:
    synced(tower, home / "docs")
    make_undecodable(home, b"bad\xff", directory=True)

    with pytest.raises(KarazhanError, match="is not a valid UTF-8 path"):
        tower.move_source("docs", f"{home}{os.sep}bad\udcff")


def test_a_move_waits_for_the_write_lock_like_other_writers(
    tower: Tower, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synced(tower, home / "docs")
    (home / "new").mkdir()
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)

    with writing(tower._layout), Tower.open(home) as other, pytest.raises(TowerBusyError):
        other.move_source("docs", home / "new")

    assert tower.sources()[0].location == home / "docs"


def test_the_command_says_where_the_source_went_and_that_nothing_was_read(
    tower: Tower, home: Path
) -> None:
    synced(tower, home / "docs")
    new = home / "new"
    (home / "docs").rename(new)

    result = run("source", "move", "docs", "new")

    assert (result.exit_code, result.stdout) == (0, f"moved source docs to {new}\n")
    assert result.stderr == (
        'karazhan: nothing was read; "karazhan sync --dry-run" shows what the next sync would'
        " change\n"
    )


def test_the_command_prints_the_source_as_json_and_nothing_on_standard_error(
    tower: Tower, home: Path
) -> None:
    synced(tower, home / "docs")
    (home / "docs").rename(home / "new")

    result = run("source", "move", "docs", "new", "--json")

    assert (result.exit_code, result.stderr) == (0, "")
    assert json.loads(result.stdout) == tower.sources()[0].to_dict()


def test_the_command_reports_an_unknown_name_in_one_line(tower: Tower) -> None:
    result = run("source", "move", "nothing", ".")

    assert (result.exit_code, result.stdout) == (1, "")
    assert result.stderr == (
        "karazhan: no source named 'nothing'; \"karazhan source list\" shows the sources\n"
    )


def overlap(name: str, other: str, location: Path) -> str:
    return (
        f"the source {name!r} overlaps the source {other!r} ({location}): a file that both read is"
        " found twice in a search"
    )


def warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def test_a_source_inside_another_or_around_it_is_added_with_a_warning(
    tower: Tower, home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (home / "docs" / "sub").mkdir(parents=True)
    tower.add_source(home / "docs")

    inner = tower.add_source(home / "docs" / "sub")

    assert inner.name == "sub"
    assert warnings(caplog) == [overlap("sub", "docs", home / "docs")]
    caplog.clear()
    tower.add_source(home, name="all")
    assert warnings(caplog) == [
        overlap("all", "docs", home / "docs"),
        overlap("all", "sub", home / "docs" / "sub"),
    ]
    assert len(tower.sources()) == 3


def test_folders_whose_names_only_start_alike_do_not_overlap(
    tower: Tower, home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    for name in ("doc", "docs", "docs-old"):
        (home / name).mkdir()
        tower.add_source(home / name)

    assert warnings(caplog) == []


def test_a_source_moved_into_another_is_warned_about_and_moved(tower: Tower, home: Path) -> None:
    (home / "docs" / "sub").mkdir(parents=True)
    (home / "wiki").mkdir()
    tower.add_source(home / "docs")
    tower.add_source(home / "wiki")

    result = run("source", "move", "wiki", str(home / "docs" / "sub"))

    assert result.exit_code == 0
    assert result.stderr.splitlines()[0] == f"karazhan: {overlap('wiki', 'docs', home / 'docs')}"
    assert tower.sources()[1].location == home / "docs" / "sub"


def test_a_work_tree_that_is_gone_from_the_new_folder_is_not_git_any_more(
    tower: Tower, home: Path
) -> None:
    root = repository(home, "repo", {"README.md": "# Repo\n"})
    tower.add_source(root)
    new = home / "copy"
    shutil.copytree(root, new)
    remove_git_folder(new)

    with pytest.raises(KarazhanError, match="which the git source 'repo' needs"):
        tower.move_source("repo", new)

    git(root, "status")  # the old work tree is left as it was
