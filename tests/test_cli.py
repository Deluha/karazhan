"""The command line: every command, its output and its exit code."""

import errno
import itertools
import json
import os
import re
import runpy
import shutil
import sqlite3  # noqa: TID251 - plants a damaged, newer or foreign tower and reads a backup
import stat
import subprocess
import sys
import types
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from karazhan import Tower, __version__, _cli, _moroes
from karazhan._cli import main
from karazhan._errors import size_text
from karazhan._moroes import Migration
from karazhan._tower import Layout, create_layout
from tests._git import commit, git, write_files
from tests._sets import question, write_golden
from tests._towers import (
    INSERT_DOCUMENT,
    NEXT_SCHEMA,
    RUNNING_AS_ROOT,
    SCHEMA,
    add_next_migration,
    fresh_tower,
    old_tower,
    writing,
)

COMMANDS = [
    "init",
    "status",
    "doctor",
    "export",
    "migrate",
    "reindex",
    "purge",
    "search",
    "read",
    "eval",
    "serve",
]
SOURCE_COMMANDS = [
    ["source", "add"],
    ["source", "list"],
    ["source", "move"],
    ["source", "remove"],
]


def run(*args: str) -> Result:
    return CliRunner().invoke(main, list(args))


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty directory that is the current one."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def tower(home: Path, monkeypatch: pytest.MonkeyPatch) -> Layout:
    """A tower in the current directory in rollback-journal mode, as configured."""
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    return fresh_tower(home)


def test_version_prints_the_package_version() -> None:
    result = run("--version")

    assert result.exit_code == 0
    assert result.output == f"karazhan {__version__}\n"


def test_python_dash_m_runs_the_command_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["karazhan", "--version"])

    with pytest.raises(SystemExit) as exit_info:
        runpy.run_module("karazhan", run_name="__main__")

    assert exit_info.value.code == 0


# ``serve`` returns no data, so it takes no --json (tests/test_netherspite.py).
@pytest.mark.parametrize("command", [name for name in COMMANDS if name != "serve"])
def test_every_command_takes_the_tower_and_json_options(command: str) -> None:
    result = run(command, "--help")

    assert result.exit_code == 0
    assert "--tower DIR" in result.output
    assert "--json" in result.output


@pytest.mark.parametrize("command", SOURCE_COMMANDS)
def test_every_source_command_takes_the_tower_and_json_options(command: list[str]) -> None:
    result = run(*command, "--help")

    assert result.exit_code == 0
    assert "--tower DIR" in result.output
    assert "--json" in result.output


@pytest.mark.parametrize("arguments", [["status", "--bogus"], ["export"], ["nothing"]])
def test_a_usage_error_exits_2(home: Path, arguments: list[str]) -> None:
    assert run(*arguments).exit_code == 2


def test_init_creates_a_tower_where_it_is_run(home: Path) -> None:
    result = run("init")

    database = home.resolve() / ".karazhan" / "tower.db"
    assert (result.exit_code, result.stdout, result.stderr) == (
        0,
        f"created tower {database}\n",
        "",
    )
    assert database.is_file()
    assert (home / ".karazhan" / "config.toml").is_file()
    assert (home / ".karazhan" / ".gitignore").read_text().endswith("*\n")


def test_init_in_the_directory_the_flag_names(home: Path) -> None:
    result = run("init", "--tower", str(home / "notes"))

    assert result.exit_code == 0
    assert (home / "notes" / ".karazhan" / "tower.db").is_file()


def test_init_json(home: Path) -> None:
    result = run("init", "--json")

    assert json.loads(result.stdout) == {
        "schema_version": 1,
        "tower": str(home.resolve() / ".karazhan" / "tower.db"),
    }


def test_a_second_init_fails_and_says_where_the_tower_is(home: Path) -> None:
    run("init")

    result = run("init")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == f"karazhan: a tower already exists in {home.resolve() / '.karazhan'}\n"


def test_status_of_an_empty_tower(tower: Layout) -> None:
    result = run("status")

    size = f"{tower.database.stat().st_size // 1024} KiB"
    assert result.exit_code == 0
    assert result.stderr == ""
    assert result.stdout == (
        f"tower       {tower.database}\n"
        f"schema      {SCHEMA} (current)\n"
        f"size        {size}\n"
        "sources     0\n"
        "documents   0\n"
        "passages    0\n"
        "vectors     0\n"
        "built with  parsers -, chunker -, tokenizer -, redaction -, embedding -\n"
        "stale       nothing\n"
    )


def test_status_names_what_was_built_and_what_is_stale(tower: Layout) -> None:
    with closing(sqlite3.connect(tower.database, isolation_level=None)) as raw:
        raw.execute(
            "INSERT INTO sources (name, kind, location, added_at) VALUES ('a', 'k', '/a', 't')"
        )
        raw.execute(INSERT_DOCUMENT, (1, 1, "x.md"))
        raw.execute("UPDATE documents SET parser_version = 0")  # built by an older markdown parser
        fingerprint = json.dumps({"parsers": {"markdown": 1}, "chunker": None})
        raw.execute("UPDATE meta SET value = ? WHERE key = 'fingerprint'", (fingerprint,))

    lines = run("status").stdout.splitlines()

    assert "sources     1" in lines
    assert 'built with  parsers {"markdown": 1}, chunker -' in lines
    assert "stale       1" in lines


def test_status_json_names_the_tower_schema_apart_from_its_own(tower: Layout) -> None:
    document = json.loads(run("status", "--json").stdout)

    assert document["schema_version"] == 1
    assert document["tower_schema_version"] == SCHEMA
    assert document["tower"] == str(tower.database)
    assert document["size_bytes"] >= tower.database.stat().st_size
    assert document["stale_documents"] == 0
    assert set(document["fingerprint"]) == {
        "parsers",
        "chunker",
        "tokenizer",
        "redaction",
        "embedding",
    }


def test_a_command_finds_the_tower_from_a_subdirectory(
    tower: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tower.root / "notes" / "2026").mkdir(parents=True)
    monkeypatch.chdir(tower.root / "notes" / "2026")

    assert run("status").stdout.startswith(f"tower       {tower.database}\n")


def test_the_flag_and_the_environment_name_a_tower(
    tower: Layout, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    monkeypatch.chdir(elsewhere)

    assert run("status").exit_code == 1
    assert run("status", "--tower", str(tower.root)).exit_code == 0
    monkeypatch.setenv("KARAZHAN_TOWER", str(tower.root))
    assert run("status").exit_code == 0


def test_without_a_tower_a_command_says_how_to_make_one(home: Path) -> None:
    result = run("status")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (
        f'karazhan: tower not found in {home.resolve()} or its parents; run "karazhan init"\n'
    )


def test_an_unknown_configuration_key_is_a_failure(tower: Layout) -> None:
    tower.config.write_text("[store]\nsize = 3\n")

    result = run("status")

    assert result.exit_code == 1
    assert "karazhan: unknown configuration key 'store.size'" in result.stderr


def test_doctor_of_a_sound_tower(tower: Layout, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_moroes, "network_filesystem", lambda _path: None)

    result = run("doctor")

    names = [line.split()[1] for line in result.stdout.splitlines()]
    assert names == [
        "sqlite",
        "schema",
        "integrity",
        "orphans",
        "index",
        "vectors",
        "meta",
        "journal",
        "permissions",
        "location",
    ]
    assert result.exit_code == 0
    assert result.stderr == ""
    lines = result.stdout.splitlines()
    assert lines[1] == f"ok    schema        version {SCHEMA} of {SCHEMA}, application id matches"
    assert lines[2] == "ok    integrity     integrity_check: ok"
    assert lines[3] == "ok    orphans       foreign_key_check: none"
    assert lines[4] == "ok    index         every passage is in the search index"
    assert lines[5] == "skip  vectors       the tower has no vectors"
    assert lines[6] == "ok    meta          created_at, created_by, last_written_by and fingerprint"
    assert lines[7] == "ok    journal       delete"
    assert "SQLite compile options" not in result.stdout


def test_doctor_verbose_lists_the_compile_options(tower: Layout) -> None:
    result = run("doctor", "--verbose")

    assert "SQLite compile options:" in result.stdout
    assert "  ENABLE_FTS5" in result.stdout


def test_doctor_json_carries_the_checks_and_the_compile_options(tower: Layout) -> None:
    document = json.loads(run("doctor", "--json").stdout)

    assert document["schema_version"] == 1
    assert document["ok"] is True
    assert [check["name"] for check in document["checks"]][:3] == ["sqlite", "schema", "integrity"]
    assert "ENABLE_FTS5" in document["sqlite_compile_options"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files inherit the folder's ACLs")
def test_doctor_warns_about_a_tower_others_can_read_and_still_exits_0(tower: Layout) -> None:
    tower.database.chmod(0o644)

    result = run("doctor")

    assert result.exit_code == 0
    assert f"warn  permissions   {tower.database} has mode 0o644" in result.stdout


def test_doctor_fails_on_a_row_without_a_parent(tower: Layout) -> None:
    with closing(sqlite3.connect(tower.database)) as raw:
        raw.execute(INSERT_DOCUMENT, (2, 99, "y.md"))
        raw.commit()

    result = run("doctor")

    assert result.exit_code == 1
    assert "fail  orphans       foreign_key_check: 1 rows with no parent" in result.stdout
    assert json.loads(run("doctor", "--json").stdout)["ok"] is False


def test_an_export_copied_over_a_new_tower_restores_it_and_its_sources_can_be_moved(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original, restored, docs = home / "original", home / "restored", home / "docs"
    write_files(docs, {"a.md": "# A\n\nzeppelin words\n"})
    original.mkdir()
    restored.mkdir()
    monkeypatch.chdir(original)
    for command in (["init"], ["source", "add", str(docs)], ["sync"], ["export", "../notes.db"]):
        assert run(*command).exit_code == 0
    monkeypatch.chdir(restored)
    assert run("init").exit_code == 0

    shutil.copyfile(home / "notes.db", restored / ".karazhan" / "tower.db")

    migrated = run("migrate")
    assert (migrated.exit_code, "already at schema" in migrated.stdout) == (0, True)
    assert run("doctor").exit_code == 0
    assert "docs/a.md:1-3" in run("search", "zeppelin").stdout
    docs.rename(home / "elsewhere")
    assert run("source", "move", "docs", str(home / "elsewhere")).exit_code == 0
    synced = run("sync", "--json")
    assert synced.exit_code == 0
    totals = json.loads(synced.stdout)["totals"]
    assert (totals["unchanged"], totals["added"], totals["changed"], totals["removed"]) == (
        1,
        0,
        0,
        0,
    )


def test_export_prints_the_path_and_reports_the_size_on_standard_error(home: Path) -> None:
    fresh_tower(home)

    result = run("export", "notes.db")

    assert result.exit_code == 0
    assert result.stdout == "notes.db\n"
    assert (
        result.stderr
        == f"karazhan: exported {size_text((home / 'notes.db').stat().st_size)}, compacted\n"
    )
    if sys.platform != "win32":
        assert stat.S_IMODE((home / "notes.db").stat().st_mode) == 0o600


def test_the_export_is_a_tower_that_opens(
    home: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    fresh_tower(home)
    run("export", "notes.db")
    elsewhere = create_layout(tmp_path_factory.mktemp("elsewhere"), {})
    shutil.copyfile(home / "notes.db", elsewhere.database)

    with Tower.open(elsewhere.root) as copy:
        assert copy.status().tower_schema_version == SCHEMA
        assert copy.doctor().ok


def test_export_json(tower: Layout) -> None:
    result = run("export", "notes.db", "--json")

    document = json.loads(result.stdout)
    assert document == {
        "schema_version": 1,
        "path": "notes.db",
        "size_bytes": (tower.root / "notes.db").stat().st_size,
    }
    assert result.stderr == ""


def test_export_does_not_overwrite_a_file(tower: Layout) -> None:
    (tower.root / "notes.db").write_text("precious")

    result = run("export", "notes.db")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == "karazhan: notes.db already exists; export does not overwrite\n"
    assert (tower.root / "notes.db").read_text() == "precious"


def test_a_second_writer_fails_with_the_busy_message(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = old_tower(home, monkeypatch)
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)

    with writing(layout, "delete"):
        result = run("migrate")

    assert result.exit_code == 1
    assert result.stderr == (
        "karazhan: another process is using this tower; try again when it finishes\n"
    )
    assert not layout.backups.exists()


def test_a_reader_is_not_stopped_by_a_writer_with_a_transaction_open(home: Path) -> None:
    layout = fresh_tower(home, "wal")

    with writing(layout, "wal") as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE meta SET value = 'uncommitted' WHERE key = 'created_by'")

        assert run("status").exit_code == 0
        assert run("doctor").exit_code == 0
        assert run("export", "notes.db").exit_code == 0
        writer.execute("ROLLBACK")


def test_migrate_of_a_current_tower_changes_nothing(tower: Layout) -> None:
    result = run("migrate")

    assert (result.exit_code, result.stdout, result.stderr) == (
        0,
        f"tower is already at schema {SCHEMA}\n",
        "",
    )
    assert not tower.backups.exists()


def test_migrate_backs_the_fixture_tower_up_then_migrates_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    layout = old_tower(home, monkeypatch)

    result = run("migrate")

    [backup] = layout.backups.glob(f"tower-v{SCHEMA}-*.db")
    assert result.exit_code == 0
    assert result.stdout == (
        f"migrated tower {layout.database} from schema {SCHEMA} to {NEXT_SCHEMA}\n"
    )
    assert result.stderr == f"karazhan: backup at {backup}\n"
    with closing(sqlite3.connect(backup)) as copy:
        assert copy.execute("SELECT text FROM passages").fetchall() == [("hello tower",)]
    assert json.loads(run("status", "--json").stdout)["tower_schema_version"] == NEXT_SCHEMA


def test_migrate_json_names_the_backup(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    layout = old_tower(home, monkeypatch)

    result = run("migrate", "--json")

    [backup] = layout.backups.glob(f"tower-v{SCHEMA}-*.db")
    assert json.loads(result.stdout) == {
        "schema_version": 1,
        "tower": str(layout.database),
        "from_version": SCHEMA,
        "to_version": NEXT_SCHEMA,
        "backup": str(backup),
        "journal_switch": None,
    }
    assert result.stderr == ""


@pytest.mark.parametrize(
    "arguments",
    [
        ["status"],
        ["doctor"],
        ["export", "notes.db"],
        ["reindex"],
        ["search", "words"],
        ["read", "docs/a.md"],
        ["eval", "--golden", "golden.jsonl"],
    ],
)
def test_every_command_but_migrate_exits_3_on_an_older_tower(
    home: Path, monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    layout = old_tower(home, monkeypatch)
    write_golden(home / "golden.jsonl", [question("one", "words")])

    result = run(*arguments)

    assert result.exit_code == 3
    assert result.stdout == ""
    assert result.stderr == (
        f"karazhan: the tower {layout.database} has schema {SCHEMA} and this Karazhan needs"
        f" {NEXT_SCHEMA};"
        ' run "karazhan migrate"\n'
    )
    assert not (home / "notes.db").exists()


def test_init_does_not_replace_an_older_tower(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    old_tower(home, monkeypatch)

    assert run("init").exit_code == 1


def test_a_tower_of_a_newer_schema_is_a_failure_not_a_migration(tower: Layout) -> None:
    with closing(sqlite3.connect(tower.database)) as raw:
        raw.execute("PRAGMA user_version = 99")

    for command in (["status"], ["migrate"]):
        result = run(*command)
        assert result.exit_code == 1
        assert f"has schema 99, newer than the schema {SCHEMA} this Karazhan knows" in result.stderr
        assert "upgrade Karazhan" in result.stderr


def test_a_file_that_is_not_a_tower_is_a_failure(tower: Layout) -> None:
    tower.database.write_bytes(b"not a database at all, just some text " * 10)

    result = run("status")

    assert result.exit_code == 1
    assert "is not a Karazhan tower" in result.stderr


@pytest.mark.parametrize(
    ("size", "text"),
    [
        (0, "0 B"),
        (1023, "1023 B"),
        (1024, "1 KiB"),
        (98304, "96 KiB"),
        (1048575, "1024 KiB"),
        (1048576, "1.0 MiB"),
        (5 * 1024**2 + 512 * 1024, "5.5 MiB"),
    ],
)
def test_sizes_read_in_kib_and_mib(size: int, text: str) -> None:
    assert size_text(size) == text


def test_a_wal_tower_migrates_under_an_explicit_delete_mode(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = old_tower(home, monkeypatch, "wal")
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")

    result = run("migrate")

    assert result.exit_code == 0
    with closing(sqlite3.connect(layout.database)) as raw:
        assert raw.execute("PRAGMA journal_mode").fetchone() == ("delete",)


def test_a_journal_switch_another_process_prevents_is_one_line_on_standard_error(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = old_tower(home, monkeypatch, "wal")
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)

    with closing(sqlite3.connect(layout.database)) as other:
        other.execute("SELECT count(*) FROM meta").fetchall()
        result = run("migrate")

    assert result.exit_code == 1
    assert result.stderr == (
        "karazhan: cannot switch the tower to journal_mode delete while another process has it"
        " open; try again when it finishes\n"
    )


def test_auto_warns_on_standard_error_and_goes_on(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = old_tower(home, monkeypatch, "wal")
    monkeypatch.setattr(_moroes, "network_filesystem", lambda _path: "nfs")
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)

    with closing(sqlite3.connect(layout.database)) as other:
        other.execute("SELECT count(*) FROM meta").fetchall()
        result = run("migrate")

    assert result.exit_code == 0
    assert result.stderr.splitlines()[0] == (
        "karazhan: the tower stays in wal mode: another process has it open"
    )
    assert result.stderr.splitlines()[1].startswith("karazhan: backup at ")


# Every failure is one line on standard error and an exit code, never a traceback.


def assert_one_clean_line(result: Result, line: str) -> None:
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == line + "\n"
    assert "Traceback" not in result.stderr
    assert result.exception is None or isinstance(result.exception, SystemExit)


def test_a_sqlite_failure_names_the_tower_and_what_was_being_done(
    tower: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_connection: object) -> None:
        raise sqlite3.DatabaseError("disk I/O error")

    monkeypatch.setattr(_moroes, "counts", fail)

    assert_one_clean_line(
        run("status"), f"karazhan: cannot read the tower {tower.database}: disk I/O error"
    )


def test_a_file_system_failure_names_the_tower_and_what_was_being_done(
    tower: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(_connection: object) -> None:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(_moroes, "counts", fail)

    assert_one_clean_line(
        run("status"), f"karazhan: cannot read the tower {tower.database}: Input/output error"
    )


def test_a_failing_export_names_the_tower(tower: Layout, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_connection: object, _destination: object) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(_moroes, "export_to", fail)

    assert_one_clean_line(
        run("export", "notes.db"),
        f"karazhan: cannot export the tower {tower.database}: database or disk is full",
    )


def test_an_export_into_a_missing_directory_is_one_line(tower: Layout) -> None:
    result = run("export", "missing/notes.db")

    target = Path("missing", "notes.db")
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr.startswith(f"karazhan: cannot write {target}: ")
    assert len(result.stderr.splitlines()) == 1
    assert "Traceback" not in result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no search permission")
@pytest.mark.skipif(RUNNING_AS_ROOT, reason="root may search any directory")
def test_a_directory_this_user_may_not_search_is_one_line(home: Path) -> None:
    locked = home / "locked"
    locked.mkdir()
    locked.chmod(0o000)
    try:
        result = run("status", "--tower", str(locked))
    finally:
        locked.chmod(0o700)

    assert_one_clean_line(
        result, f"karazhan: cannot look for a tower in {locked.resolve()}: Permission denied"
    )


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not remove a working directory")
@pytest.mark.parametrize("command", ["status", "init"])
def test_a_working_directory_that_was_removed_is_one_line(
    home: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    gone = home / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()

    result = run(command)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert result.stderr.startswith("karazhan: the current directory no longer exists (")
    assert "Traceback" not in result.stderr


def test_a_tower_that_cannot_be_created_is_one_line(home: Path) -> None:
    (home / ".karazhan").write_text("a file, not a directory")

    result = run("init")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr.startswith(f"karazhan: cannot create {home.resolve() / '.karazhan'}:")
    assert len(result.stderr.splitlines()) == 1
    assert "Traceback" not in result.stderr


def test_a_karazhan_file_with_no_schema_is_a_failure_with_a_remedy_not_a_migration(
    home: Path,
) -> None:
    layout = create_layout(home, {})
    with closing(sqlite3.connect(layout.database)) as raw:
        raw.execute(f"PRAGMA application_id = {0x4B5A484E}")

    for arguments in (["status"], ["migrate"], ["init"]):
        result = run(*arguments)
        assert result.exit_code == 1

    assert 'remove it and run "karazhan init"' in run("status").stderr


def test_a_failing_migration_is_one_line_naming_it_the_schema_and_the_backup(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = old_tower(home, monkeypatch)
    broken = Migration(NEXT_SCHEMA + 1, f"{NEXT_SCHEMA + 1:04d}_broken", "INSERT INTO nowhere;\n")
    add_next_migration(monkeypatch, broken)

    result = run("migrate")

    [backup] = layout.backups.glob(f"tower-v{SCHEMA}-*.db")
    assert result.exit_code == 1
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert result.stderr.startswith(f"karazhan: migration {broken.name} failed: ")
    assert (
        f"left at schema {NEXT_SCHEMA}, as the transaction was rolled back; the backup is at"
        f" {backup}" in result.stderr
    )
    assert "Traceback" not in result.stderr


# The configured journal mode reaches a tower that already exists.


def set_journal_mode(layout: Layout, mode: str) -> None:
    layout.config.write_text(f'[store]\njournal_mode = "{mode}"\n', encoding="utf-8")


def test_doctor_warns_when_the_configured_journal_mode_is_not_the_towers_and_migrate_fixes_it(
    home: Path,
) -> None:
    layout = fresh_tower(home, "wal")
    set_journal_mode(layout, "delete")

    warned = run("doctor")
    migrated = run("migrate")
    after = run("doctor")

    assert warned.exit_code == 0
    assert (
        'warn  journal       wal, but the configuration asks for delete; run "karazhan migrate" to'
        " switch" in warned.stdout
    )
    assert (migrated.exit_code, migrated.stdout) == (0, f"tower is already at schema {SCHEMA}\n")
    assert migrated.stderr == "karazhan: journal mode switched from wal to delete\n"
    assert "ok    journal       delete\n" in after.stdout
    assert run("migrate").stderr == ""


def test_migrate_json_names_the_journal_switch_and_prints_no_note(home: Path) -> None:
    layout = fresh_tower(home, "wal")
    set_journal_mode(layout, "delete")

    result = run("migrate", "--json")

    assert json.loads(result.stdout)["journal_switch"] == {"from": "wal", "to": "delete"}
    assert result.stderr == ""
    assert json.loads(run("migrate", "--json").stdout)["journal_switch"] is None


def test_migrate_reports_a_schema_step_and_a_journal_switch_together(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = old_tower(home, monkeypatch, "wal")
    set_journal_mode(layout, "delete")

    result = run("migrate")

    assert result.exit_code == 0
    lines = result.stderr.splitlines()
    assert lines[0].startswith("karazhan: backup at ")
    assert lines[1:] == ["karazhan: journal mode switched from wal to delete"]


def test_a_damaged_fingerprint_is_one_line_for_status_and_a_failed_check_for_doctor(
    tower: Layout,
) -> None:
    with closing(sqlite3.connect(tower.database)) as raw:
        raw.execute("UPDATE meta SET value = 'not json' WHERE key = 'fingerprint'")
        raw.commit()

    result = run("status")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert result.stderr.startswith(
        f"karazhan: the tower {tower.database} has a damaged 'fingerprint' row in meta: "
    )
    assert "Traceback" not in result.stderr
    doctor = run("doctor")
    assert doctor.exit_code == 1
    assert "fail  meta          the 'fingerprint' row is damaged: " in doctor.stdout


def test_a_damaged_lock_file_is_one_line_naming_it_and_the_remedy(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = old_tower(home, monkeypatch)
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    layout.write_lock.write_bytes(b"not a lock, just some text " * 20)

    result = run("migrate")

    assert result.exit_code == 1
    assert result.stdout == ""
    assert len(result.stderr.splitlines()) == 1
    assert result.stderr.startswith(f"karazhan: {layout.write_lock} is damaged (")
    assert result.stderr.endswith("remove it and try again\n")
    assert "Traceback" not in result.stderr


def test_doctor_names_a_missing_meta_table_and_still_prints_the_other_checks(tower: Layout) -> None:
    with closing(sqlite3.connect(tower.database)) as raw:
        raw.execute("DROP TABLE meta")

    result = run("doctor")

    assert result.exit_code == 1
    assert "fail  meta          no meta table\n" in result.stdout
    assert "ok    integrity     integrity_check: ok\n" in result.stdout
    assert "ok    journal       delete\n" in result.stdout
    assert result.stderr == ""


# Sources: the commands that register what a tower indexes.


def make_source(home: Path, name: str) -> Path:
    path = home / name
    path.mkdir()
    return path


def test_source_add_registers_a_folder_and_says_so(tower: Layout) -> None:
    docs = make_source(tower.root, "docs")

    result = run("source", "add", "docs")

    assert (result.exit_code, result.stdout, result.stderr) == (
        0,
        f"added source docs (directory) {docs.resolve()}\n",
        "",
    )


def test_source_add_picks_git_at_a_work_tree_and_takes_a_name_and_a_kind(tower: Layout) -> None:
    repos = [make_source(tower.root, "repo"), make_source(tower.root, "other")]
    for repo in repos:
        git(repo, "init", "-q")
        commit(repo, {"README.md": "# Hello\n"}, "first")

    auto = run("source", "add", "repo")
    chosen = run("source", "add", "other", "--name", "plain", "--kind", "directory")

    assert auto.stdout == f"added source repo (git) {repos[0].resolve()}\n"
    assert chosen.stdout == f"added source plain (directory) {repos[1].resolve()}\n"


def test_source_add_json(tower: Layout) -> None:
    docs = make_source(tower.root, "docs")

    document = json.loads(run("source", "add", "docs", "--json").stdout)

    assert document == {
        "schema_version": 1,
        "name": "docs",
        "kind": "directory",
        "location": str(docs.resolve()),
        "documents": 0,
        "passages": 0,
        "added_at": document["added_at"],
        "synced_at": None,
        "revision": None,
        "revision_dirty": None,
    }


def test_source_list_is_a_table_with_never_for_a_source_not_synced(tower: Layout) -> None:
    docs, wiki = make_source(tower.root, "docs"), make_source(tower.root, "wiki")
    run("source", "add", "wiki")
    run("source", "add", "docs")

    result = run("source", "list")

    assert result.exit_code == 0
    assert result.stderr == ""
    assert result.stdout.splitlines() == [
        "name  kind       documents  synced  location",
        f"docs  directory  0          never   {docs.resolve()}",
        f"wiki  directory  0          never   {wiki.resolve()}",
    ]


def test_source_list_shows_when_a_source_was_synced(tower: Layout) -> None:
    make_source(tower.root, "docs")
    run("source", "add", "docs")
    with closing(sqlite3.connect(tower.database)) as raw:
        raw.execute("UPDATE sources SET synced_at = '2026-12-16T10:00:00Z'")
        raw.commit()

    [header, row] = run("source", "list").stdout.splitlines()

    assert header.split() == ["name", "kind", "documents", "synced", "location"]
    assert row.split()[3] == "2026-12-16T10:00:00Z"


def test_source_list_of_an_empty_tower_says_how_to_add_one(tower: Layout) -> None:
    result = run("source", "list")

    assert (result.exit_code, result.stderr) == (0, "")
    assert result.stdout == 'no sources; add one with "karazhan source add PATH"\n'


def test_source_list_json(tower: Layout) -> None:
    docs = make_source(tower.root, "docs")
    run("source", "add", "docs")

    document = json.loads(run("source", "list", "--json").stdout)

    [entry] = document["sources"]
    assert document["schema_version"] == 1
    assert "schema_version" not in entry
    assert entry["location"] == str(docs.resolve())
    assert json.loads(run("source", "remove", "docs", "--json").stdout)["name"] == "docs"
    assert json.loads(run("source", "list", "--json").stdout) == {
        "schema_version": 1,
        "sources": [],
    }


def test_source_remove_says_how_many_documents_went_and_leaves_the_files(tower: Layout) -> None:
    docs = make_source(tower.root, "docs")
    (docs / "a.md").write_text("# A\n")
    run("source", "add", "docs")
    with closing(sqlite3.connect(tower.database)) as raw:
        for path in ("a.md", "b.md"):
            raw.execute(
                "INSERT INTO documents (source_id, path, content_hash, size, modified_ns, parser,"
                " parser_version, chunker_version, synced_at)"
                " VALUES (1, ?, 'h', 1, 1, 'markdown', 1, 1, 't')",
                (path,),
            )
        raw.commit()

    result = run("source", "remove", "docs")

    assert (result.exit_code, result.stdout, result.stderr) == (
        0,
        "removed source docs (2 documents)\n",
        "",
    )
    assert (docs / "a.md").read_text() == "# A\n"
    assert json.loads(run("status", "--json").stdout)["documents"] == 0


def test_source_remove_of_one_document_is_singular(tower: Layout) -> None:
    make_source(tower.root, "docs")
    run("source", "add", "docs")
    with closing(sqlite3.connect(tower.database)) as raw:
        raw.execute(
            "INSERT INTO documents (source_id, path, content_hash, size, modified_ns, parser,"
            " parser_version, chunker_version, synced_at)"
            " VALUES (1, 'a.md', 'h', 1, 1, 'markdown', 1, 1, 't')"
        )
        raw.commit()

    assert run("source", "remove", "docs").stdout == "removed source docs (1 document)\n"


def test_a_source_name_taken_is_one_line_that_suggests_name(tower: Layout) -> None:
    make_source(tower.root, "docs")
    run("source", "add", "docs")
    make_source(make_source(tower.root, "other"), "docs")

    result = run("source", "add", str(Path("other", "docs")))

    assert_one_clean_line(
        result, "karazhan: a source named 'docs' already exists; choose another name with --name"
    )


def test_a_location_registered_twice_is_one_line_naming_the_source(tower: Layout) -> None:
    docs = make_source(tower.root, "docs")
    run("source", "add", "docs")

    result = run("source", "add", "docs", "--name", "again")

    assert_one_clean_line(result, f"karazhan: {docs.resolve()} is already the source 'docs'")


def test_a_source_path_that_is_missing_or_not_a_directory_is_one_line(tower: Layout) -> None:
    (tower.root / "notes.md").write_text("# Notes\n")

    assert_one_clean_line(
        run("source", "add", "missing"), f"karazhan: {tower.root / 'missing'} does not exist"
    )
    assert_one_clean_line(
        run("source", "add", "notes.md"), f"karazhan: {tower.root / 'notes.md'} is not a directory"
    )


def test_removing_an_unknown_source_is_one_line(tower: Layout) -> None:
    assert_one_clean_line(
        run("source", "remove", "nope"),
        "karazhan: no source named 'nope'; \"karazhan source list\" shows the sources",
    )


def test_an_unknown_source_kind_is_a_usage_error(tower: Layout) -> None:
    make_source(tower.root, "docs")

    result = run("source", "add", "docs", "--kind", "wiki")

    assert result.exit_code == 2
    assert "'wiki' is not one of 'auto', 'directory', 'git'" in result.stderr
    assert json.loads(run("source", "list", "--json").stdout)["sources"] == []


def test_git_chosen_for_a_folder_that_is_not_a_work_tree_is_one_line(tower: Layout) -> None:
    docs = make_source(tower.root, "docs")

    result = run("source", "add", "docs", "--kind", "git")

    assert_one_clean_line(
        result,
        f"karazhan: {docs.resolve()} is not the top level of a git work tree (git must be"
        " installed); use --kind auto to pick one that fits",
    )


@pytest.mark.parametrize(
    "arguments", [["source", "list"], ["source", "add", "docs"], ["source", "remove", "docs"]]
)
def test_the_source_commands_exit_3_on_an_older_tower(
    home: Path, monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    old_tower(home, monkeypatch)
    make_source(home, "docs")

    result = run(*arguments)

    assert result.exit_code == 3
    assert result.stdout == ""
    assert 'run "karazhan migrate"' in result.stderr


def test_the_source_commands_need_a_tower(home: Path) -> None:
    result = run("source", "list")

    assert result.exit_code == 1
    assert result.stderr.startswith("karazhan: tower not found in ")


LONG = " ".join(f"word{i}" for i in range(30))
NOTES = {
    "guides/a.md": "# Guide\n\n## Alpha\n\nzebra text\n",
    "b.txt": "zebra\nsecond line\n",
    "c.md": "# Long\n\n" + LONG + " zebra " + LONG.replace("word", "more") + "\n",
}


def searchable(home: Path, files: dict[str, str] | None = None) -> None:
    """A source named docs, synced, in the tower of the current directory."""
    docs = home / "docs"
    docs.mkdir(exist_ok=True)
    write_files(docs, NOTES if files is None else files)
    with Tower.open(home) as opened:
        opened.add_source(docs, name="docs")
        opened.sync()


def at_terminal(monkeypatch: pytest.MonkeyPatch, *seconds: float) -> None:
    """Make standard error a terminal, and the clock of the command read these times in turn."""
    ticks = iter(seconds)
    monkeypatch.setattr(_cli, "_is_terminal", lambda: True)
    monkeypatch.setattr(_cli, "time", types.SimpleNamespace(perf_counter=lambda: next(ticks)))


def test_search_prints_the_citation_the_heading_path_and_the_snippet(tower: Layout) -> None:
    searchable(tower.root, {"guides/a.md": NOTES["guides/a.md"]})

    result = run("search", "zebra")

    assert (result.exit_code, result.stderr) == (0, "")
    assert result.stdout == "docs/guides/a.md:3-5  Guide > Alpha\n  ## Alpha zebra text\n"


def test_search_cites_a_passage_with_no_heading_by_its_path_alone_and_a_single_line_by_its_number(
    tower: Layout,
) -> None:
    searchable(tower.root, {"b.txt": "zebra\n"})

    result = run("search", "zebra")

    assert result.stdout == "docs/b.txt:1\n  zebra\n"


def test_search_separates_the_results_by_a_blank_line_and_wraps_the_snippet(
    tower: Layout,
) -> None:
    searchable(tower.root, {k: v for k, v in NOTES.items() if k != "guides/a.md"})

    result = run("search", "zebra")

    assert result.stdout == (
        "docs/b.txt:1-2\n"
        "  zebra second line\n"  # the newline became a space
        "\n"
        "docs/c.md:1-3  Long\n"
        "  ...word19 word20 word21 word22 word23 word24 word25 word26 word27 word28\n"
        "  word29 zebra more0 more1 more2 more3 more4 more5 more6 more7 more8 more9\n"
        "  more10 more11...\n"
    )
    assert max(len(line) for line in result.stdout.splitlines()) <= 78


def test_search_spells_out_the_control_characters_of_the_text_and_json_keeps_them(
    tower: Layout,
) -> None:
    hostile = "zebra \x1b]0;pwned\x07 and \x9b31m and \x7f"
    searchable(tower.root, {"a.md": f"# Head\x1b[2J\n\n{hostile}\n"})

    result = run("search", "zebra")

    assert result.exit_code == 0
    assert result.stdout == (
        "docs/a.md:1-3  Head\\x1b[2J\n"
        "  # Head\\x1b[2J zebra \\x1b]0;pwned\\x07 and \\x9b31m and \\x7f\n"
    )
    document = json.loads(run("search", "zebra", "--json").stdout)
    assert hostile in document["results"][0]["text"]


def test_search_does_not_fail_on_a_character_the_console_cannot_encode(tower: Layout) -> None:
    # A redirect on Windows encodes with the code page; PYTHONIOENCODING stands in for it.
    searchable(tower.root, {"a.md": "# Notes\n\nzebra 日本語 and ✓ \u00e9\n"})
    environment = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}

    done = subprocess.run(
        [sys.executable, "-m", "karazhan", "search", "zebra"],
        cwd=tower.root,
        env=environment,
        capture_output=True,
        check=False,
        timeout=120,
    )

    assert done.returncode == 0, done.stderr
    assert b"Traceback" not in done.stderr
    # Text-mode standard output writes the platform's line ending (\r\n on Windows).
    assert done.stdout.decode("cp1252").replace("\r\n", "\n") == (
        "docs/a.md:1-3  Notes\n  # Notes zebra \\u65e5\\u672c\\u8a9e and \\u2713 \xe9\n"
    )


def test_search_wraps_a_snippet_at_78_columns_indent_included(tower: Layout) -> None:
    words = (
        " ".join(f"x{i:04d}" for i in range(15))
        + " zebra "
        + " ".join(f"y{i:04d}" for i in range(15))
    )
    searchable(tower.root, {"a.txt": words + "\n"})

    _, *lines = run("search", "zebra").stdout.splitlines()

    assert len(lines) >= 2
    assert all(line.startswith("  ") for line in lines)
    assert max(len(line) for line in lines) <= 78
    for line, after in itertools.pairwise(lines):
        # each line is as full as it can be: the next word would not have fitted
        assert len(line) + 1 + len(after.split()[0]) > 78


def test_search_with_json_prints_the_query_and_the_results(tower: Layout) -> None:
    searchable(tower.root)

    result = run("search", "zebra", "--json")

    document = json.loads(result.stdout)
    assert (result.exit_code, result.stderr) == (0, "")
    keys = ["schema_version", "query", "mode", "reranker", "results", "omitted"]
    assert list(document) == keys
    assert (document["schema_version"], document["query"]) == (1, "zebra")
    assert document["mode"] == "lexical"  # no model, so auto searches by words
    [first] = [r for r in document["results"] if r["path"] == "guides/a.md"]
    assert first["citation"] == "docs/guides/a.md:3-5"
    assert first["heading_path"] == ["Guide", "Alpha"]
    assert (first["source"], first["path"], first["title"]) == ("docs", "guides/a.md", "Guide")
    assert first["revision"] is None
    assert first["revision_dirty"] is None
    assert len(document["results"]) == 3


def test_search_with_json_and_no_match_has_an_empty_list_and_no_message(tower: Layout) -> None:
    searchable(tower.root)

    result = run("search", "nothing", "--json")

    assert (result.exit_code, result.stderr) == (0, "")
    document = {
        "schema_version": 1,
        "query": "nothing",
        "mode": "lexical",
        "reranker": None,
        "results": [],
        "omitted": [],
    }
    assert json.loads(result.stdout) == document


def test_search_with_no_match_says_so_on_standard_error_and_exits_0(tower: Layout) -> None:
    searchable(tower.root)

    result = run("search", "nothing")

    assert result.exit_code == 0
    assert result.stdout == ""
    assert result.stderr == 'karazhan: no passage matches "nothing"\n'


def test_search_takes_a_query_that_starts_with_a_dash_after_two_dashes(tower: Layout) -> None:
    searchable(tower.root, {"guides/a.md": NOTES["guides/a.md"]})

    plain = run("search", "-zebra")
    after = run("search", "--", "-zebra")

    assert plain.exit_code == 2
    assert (after.exit_code, after.stderr) == (0, "")
    assert after.stdout.startswith("docs/guides/a.md:")
    assert 'karazhan search -- "-the"' in run("search", "--help").output


def test_search_spells_out_an_argument_that_is_not_text_in_its_message(tower: Layout) -> None:
    searchable(tower.root)

    result = run("search", "\udc80")

    assert (result.exit_code, result.stdout) == (0, "")
    assert result.stderr == 'karazhan: no passage matches "\\udc80"\n'


@pytest.mark.parametrize(
    ("budget", "notice"),
    [
        ("1", "2 results left out by the budget of 1 word"),
        ("10", "1 result left out by the budget of 10 words"),
    ],
)
@pytest.mark.parametrize("layout", [[], ["--markdown"]])
def test_search_says_on_standard_error_what_the_budget_left_out(
    tower: Layout, budget: str, notice: str, layout: list[str]
) -> None:
    searchable(tower.root)  # the three passages with the word, of 4, 4 and 101 words

    result = run("search", "zebra", "--budget", budget, *layout)
    document = json.loads(run("search", "zebra", "--budget", budget, "--json").stdout)

    assert result.exit_code == 0
    assert result.stderr == f"karazhan: {notice}; raise it with --budget\n"
    assert all(found["citation"] in result.stdout for found in document["results"])
    assert not any(citation in result.stdout for citation in document["omitted"])
    assert len(document["results"]) + len(document["omitted"]) == 3


def test_search_with_json_reports_what_the_budget_left_out_in_the_document_alone(
    tower: Layout,
) -> None:
    searchable(tower.root)

    result = run("search", "zebra", "--budget", "1", "--json")

    assert (result.exit_code, result.stderr) == (0, "")
    assert len(json.loads(result.stdout)["omitted"]) == 2


def test_search_markdown_prints_the_passages_to_paste_into_a_prompt(tower: Layout) -> None:
    searchable(tower.root, {"guides/a.md": NOTES["guides/a.md"]})

    result = run("search", "zebra", "--markdown")

    with Tower.open(tower.root) as opened:
        assert result.stdout == opened.search("zebra").to_markdown()
    assert (result.exit_code, result.stderr) == (0, "")
    assert result.stdout.endswith("```text\n## Alpha\n\nzebra text\n```\n")


def test_search_markdown_names_the_mode_only_at_a_terminal(
    tower: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    searchable(tower.root)
    at_terminal(monkeypatch, 0.0, 0.012)

    result = run("search", "zebra", "--markdown")

    assert result.stderr == "Medivh found 3 results in 12 ms (lexical)\n"
    assert result.stdout.startswith("The passages below")


def test_search_markdown_with_no_match_prints_only_the_message(tower: Layout) -> None:
    searchable(tower.root)

    result = run("search", "nothing", "--markdown")

    assert (result.exit_code, result.stdout) == (0, "")
    assert result.stderr == 'karazhan: no passage matches "nothing"\n'


@pytest.mark.parametrize(
    "options", [["--markdown", "--json"], ["--budget", "0"], ["--budget", str(2**63)]]
)
def test_search_refuses_these_options_as_a_usage_error(tower: Layout, options: list[str]) -> None:
    result = run("search", "zebra", *options)

    assert (result.exit_code, result.stdout) == (2, "")


@pytest.mark.parametrize("flag", ["-n", "--limit"])
def test_search_limit_caps_the_results(tower: Layout, flag: str) -> None:
    searchable(tower.root)

    assert len(json.loads(run("search", "zebra", flag, "2", "--json").stdout)["results"]) == 2
    assert len(json.loads(run("search", "zebra", "--json").stdout)["results"]) == 3
    assert len(json.loads(run("search", "zebra", flag, "1", "--json").stdout)["results"]) == 1


def test_search_without_a_limit_shows_ten(tower: Layout) -> None:
    searchable(tower.root, {f"n{i:02d}.txt": f"zebra {i}\n" for i in range(12)})

    assert len(json.loads(run("search", "zebra", "--json").stdout)["results"]) == 10


def test_search_filters_by_source_path_and_type_each_repeatable(tower: Layout) -> None:
    searchable(tower.root)
    more = tower.root / "more"
    more.mkdir()
    write_files(more, {"z.md": "# Z\n\nzebra\n"})
    assert run("source", "add", "more").exit_code == 0
    assert run("sync").exit_code == 0

    def cited(*arguments: str) -> list[str]:
        result = run("search", "zebra", "--json", *arguments)
        assert result.exit_code == 0, result.stderr
        return sorted(r["citation"] for r in json.loads(result.stdout)["results"])

    assert cited("--source", "more") == ["more/z.md:1-3"]
    assert len(cited("--source", "more", "--source", "docs")) == 4
    assert cited("--path", "*.txt") == ["docs/b.txt:1-2"]
    assert cited("--path", "*.txt", "--path", "z.md") == ["docs/b.txt:1-2", "more/z.md:1-3"]
    assert cited("--type", "text") == ["docs/b.txt:1-2"]
    assert len(cited("--type", "text", "--type", "markdown")) == 4
    assert cited("--source", "docs", "--path", "*.md", "--type", "markdown") == [
        "docs/c.md:1-3",
        "docs/guides/a.md:3-5",
    ]
    assert cited("--source", "more", "--type", "text") == []


def test_search_takes_the_tower_from_its_flag(
    home: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    fresh_tower(elsewhere)
    docs = elsewhere / "docs"
    docs.mkdir()
    write_files(docs, {"a.txt": "zebra\n"})
    with Tower.open(elsewhere) as opened:
        opened.add_source(docs)
        opened.sync()

    result = run("search", "zebra", "--tower", str(elsewhere))

    assert result.stdout == "docs/a.txt:1\n  zebra\n"


def test_search_at_a_terminal_ends_with_the_banner_on_standard_error(
    tower: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    searchable(tower.root)
    at_terminal(monkeypatch, 10.0, 10.5)

    result = run("search", "zebra")

    assert result.stderr == "Medivh found 3 results in 500 ms (lexical)\n"
    assert result.stdout.startswith("docs/")


def test_the_banner_says_one_passage_in_the_singular(
    tower: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    searchable(tower.root)
    at_terminal(monkeypatch, 3.0, 3.0079)

    assert run("search", "alpha").stderr == "Medivh found 1 result in 7 ms (lexical)\n"


def test_no_banner_follows_the_no_match_message(
    tower: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    searchable(tower.root)
    at_terminal(monkeypatch, 3.0, 3.0079)

    assert run("search", "zzz").stderr == 'karazhan: no passage matches "zzz"\n'


def test_the_banner_is_left_out_with_json_and_when_standard_error_is_not_a_terminal(
    tower: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    searchable(tower.root)

    assert run("search", "zebra").stderr == ""
    at_terminal(monkeypatch, 1.0, 2.0)
    assert run("search", "zebra", "--json").stderr == ""


def test_search_with_an_unknown_source_exits_1(tower: Layout) -> None:
    searchable(tower.root)

    result = run("search", "zebra", "--source", "nope")

    assert_one_clean_line(
        result, "karazhan: no source named 'nope'; \"karazhan source list\" shows the sources"
    )


@pytest.mark.parametrize(
    "arguments",
    [
        ["search"],
        ["search", "zebra", "--type", "docx"],
        ["search", "zebra", "--limit", "0"],
        ["search", "zebra", "-n", "-3"],
        ["search", "zebra", "-n", "many"],
        ["search", "zebra", "-n", "99999999999999999999"],
    ],
)
def test_search_usage_errors_exit_2(tower: Layout, arguments: list[str]) -> None:
    searchable(tower.root)

    result = run(*arguments)

    assert result.exit_code == 2
    assert result.stdout == ""


def test_search_names_the_file_types_it_knows_for_a_bad_type(tower: Layout) -> None:
    result = run("search", "zebra", "--type", "docx")

    assert "'docx' is not one of 'html', 'markdown', 'python', 'rst', 'text'" in result.stderr


def test_search_needs_a_tower(home: Path) -> None:
    result = run("search", "zebra")

    assert result.exit_code == 1
    assert result.stderr.startswith("karazhan: tower not found in ")


def test_search_help_names_every_flag_in_plain_words() -> None:
    result = run("search", "--help")

    assert result.exit_code == 0
    for flag in (
        "-n, --limit",
        "--source NAME",
        "--path GLOB",
        "--type [",
        "--tower DIR",
        "--json",
    ):
        assert flag in result.output
    assert re.search(r"Attumen|Moroes|Medivh", result.output) is None
