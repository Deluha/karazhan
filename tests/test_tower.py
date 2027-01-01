"""The tower: its layout, discovery and configuration, and the Python API."""

import dataclasses
import json
import re
import sqlite3  # noqa: TID251 - plants rows and a second connection the store would not make
import stat
import subprocess
import sys
import tomllib
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

import karazhan
from karazhan import (
    DoctorCheck,
    DoctorReport,
    ExportResult,
    KarazhanError,
    MigrateResult,
    Status,
    Tower,
    TowerBusyError,
    TowerNeedsMigrationError,
    TowerNotFoundError,
    _moroes,
)
from karazhan._embedders import EMBEDDERS
from karazhan._errors import ConfigError, TowerExistsError, TowerTooNewError
from karazhan._tower import (
    CONFIG_TEMPLATE,
    GITIGNORE,
    CreateResult,
    Layout,
    create_layout,
    find_layout,
    load_config,
)
from tests._git import write_files
from tests._towers import (
    INSERT_DOCUMENT,
    LATEST_FIXTURE,
    NEXT_SCHEMA,
    SCHEMA,
    add_next_migration,
    damaged_tower,
    fresh_tower,
    old_tower,
    writing,
)


def make_tower(root: Path) -> Layout:
    """A directory that find_layout accepts as a tower; the store is not under test here."""
    layout = Layout(root.resolve())
    layout.directory.mkdir(parents=True)
    layout.database.touch()
    return layout


def test_a_tower_is_laid_out_in_the_given_directory(tmp_path: Path) -> None:
    layout = create_layout(tmp_path, {})

    assert layout.root == tmp_path.resolve()
    assert layout.directory == tmp_path.resolve() / ".karazhan"
    assert layout.database == layout.directory / "tower.db"
    assert layout.gitignore.read_text(encoding="utf-8") == GITIGNORE
    assert layout.config.read_text(encoding="utf-8") == CONFIG_TEMPLATE


def test_the_gitignore_keeps_the_tower_out_of_a_repository(tmp_path: Path) -> None:
    lines = create_layout(tmp_path, {}).gitignore.read_text(encoding="utf-8").splitlines()

    assert lines[0].startswith("#")
    assert lines[1:] == ["*"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files inherit the folder's ACLs")
def test_the_directory_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    directory = create_layout(tmp_path, {}).directory

    assert stat.S_IMODE(directory.stat().st_mode) == 0o700


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files inherit the folder's ACLs")
def test_an_existing_directory_is_made_private_too(tmp_path: Path) -> None:
    (tmp_path / ".karazhan").mkdir(mode=0o755)
    (tmp_path / ".karazhan").chmod(0o755)

    create_layout(tmp_path, {})

    assert stat.S_IMODE((tmp_path / ".karazhan").stat().st_mode) == 0o700


def test_a_directory_that_does_not_exist_yet_is_created(tmp_path: Path) -> None:
    layout = create_layout(tmp_path / "new" / "notes", {})

    assert layout.config.is_file()


def test_the_default_directory_is_the_current_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    assert create_layout(None, {}).root == tmp_path.resolve()


def test_the_environment_names_the_directory_when_no_path_is_given(tmp_path: Path) -> None:
    named, other = tmp_path / "named", tmp_path / "other"
    named.mkdir()
    other.mkdir()

    assert create_layout(None, {"KARAZHAN_TOWER": str(named)}).root == named.resolve()
    assert create_layout(other, {"KARAZHAN_TOWER": str(named)}).root == other.resolve()


def test_a_second_tower_is_refused(tmp_path: Path) -> None:
    make_tower(tmp_path)

    with pytest.raises(TowerExistsError, match=r"a tower already exists in .*\.karazhan"):
        create_layout(tmp_path, {})


def test_a_file_written_before_init_is_kept(tmp_path: Path) -> None:
    (tmp_path / ".karazhan").mkdir()
    (tmp_path / ".karazhan" / "config.toml").write_text('[store]\njournal_mode = "wal"\n')

    layout = create_layout(tmp_path, {})

    assert load_config(layout, {}).journal_mode == "wal"


def test_the_nearest_tower_above_the_current_directory_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_tower(tmp_path)
    nested = tmp_path / "notes" / "2026"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)

    assert find_layout(None, {}).root == tmp_path.resolve()


def test_the_nearest_of_two_towers_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_tower(tmp_path)
    inner = make_tower(tmp_path / "project")
    monkeypatch.chdir(inner.root)

    assert find_layout(None, {}).root == inner.root


def test_a_directory_without_a_database_is_not_a_tower(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".karazhan").mkdir()
    monkeypatch.chdir(tmp_path)

    with pytest.raises(TowerNotFoundError, match=r'in .* or its parents; run "karazhan init"'):
        find_layout(None, {})


def test_the_flag_beats_the_environment_beats_the_walk_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    above = make_tower(tmp_path / "above")
    flagged = make_tower(tmp_path / "flagged")
    environment = make_tower(tmp_path / "environment")
    monkeypatch.chdir(above.root)

    assert find_layout(flagged.root, {"KARAZHAN_TOWER": str(environment.root)}) == flagged
    assert find_layout(None, {"KARAZHAN_TOWER": str(environment.root)}) == environment
    assert find_layout(None, {"KARAZHAN_TOWER": ""}) == above


def test_a_named_directory_is_not_searched_upwards(tmp_path: Path) -> None:
    make_tower(tmp_path)
    (tmp_path / "below").mkdir()

    with pytest.raises(TowerNotFoundError, match=r"tower not found in .*below; run"):
        find_layout(tmp_path / "below", {})


def test_the_template_is_the_default_configuration(tmp_path: Path) -> None:
    layout = create_layout(tmp_path, {})

    assert tomllib.loads(CONFIG_TEMPLATE) == {
        "store": {"journal_mode": "auto"},
        "sync": {"max_file_size": 1024**2},
        "embedding": {"model": "auto"},
        "search": {"reranker": "none"},
    }
    assert load_config(layout, {}) == load_config(Layout(tmp_path / "none"), {})
    assert load_config(layout, {}).journal_mode == "auto"
    assert load_config(layout, {}).max_file_size == 1024**2


def test_without_a_file_the_default_applies(tmp_path: Path) -> None:
    assert load_config(Layout(tmp_path), {}).journal_mode == "auto"


def test_the_file_beats_the_default_and_the_environment_beats_the_file(tmp_path: Path) -> None:
    layout = create_layout(tmp_path, {})
    layout.config.write_text('[store]\njournal_mode = "delete"\n', encoding="utf-8")

    assert load_config(layout, {}).journal_mode == "delete"
    assert load_config(layout, {"KARAZHAN_JOURNAL_MODE": "wal"}).journal_mode == "wal"
    assert load_config(layout, {"KARAZHAN_JOURNAL_MODE": ""}).journal_mode == "delete"


def test_an_empty_file_or_table_means_the_default(tmp_path: Path) -> None:
    layout = create_layout(tmp_path, {})

    for text in ("", "[store]\n"):
        layout.config.write_text(text, encoding="utf-8")
        assert load_config(layout, {}).journal_mode == "auto"


@pytest.mark.parametrize(
    ("text", "key"),
    [
        ("[store]\nsize = 3\n", "store.size"),
        ("[sync]\nlimit = 3\n", "sync.limit"),
        ('[embedding]\nname = "x"\n', "embedding.name"),
        ('[index]\nmode = "x"\n', "index"),
        ('journal_mode = "wal"\n', "journal_mode"),
    ],
)
def test_an_unknown_key_is_an_error(tmp_path: Path, text: str, key: str) -> None:
    layout = create_layout(tmp_path, {})
    layout.config.write_text(text, encoding="utf-8")

    with pytest.raises(ConfigError, match=f"unknown configuration key '{key}' in .*config.toml"):
        load_config(layout, {})


def test_a_bad_file_is_an_error_even_when_the_environment_overrides_it(tmp_path: Path) -> None:
    layout = create_layout(tmp_path, {})
    layout.config.write_text("[store\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="not valid TOML"):
        load_config(layout, {"KARAZHAN_JOURNAL_MODE": "wal"})


def test_the_size_limit_is_a_megabyte_unless_the_file_or_the_environment_says_otherwise(
    tmp_path: Path,
) -> None:
    layout = create_layout(tmp_path, {})
    layout.config.write_text("[sync]\nmax_file_size = 2048\n", encoding="utf-8")

    assert load_config(Layout(tmp_path / "none"), {}).max_file_size == 1_048_576
    assert load_config(layout, {}).max_file_size == 2048
    assert load_config(layout, {"KARAZHAN_MAX_FILE_SIZE": "4096"}).max_file_size == 4096
    assert load_config(layout, {"KARAZHAN_MAX_FILE_SIZE": ""}).max_file_size == 2048


@pytest.mark.parametrize("value", ["0", "-5", '"big"', "1.5", "true"])
def test_a_bad_size_limit_in_the_file_names_the_key_and_the_file(
    tmp_path: Path, value: str
) -> None:
    layout = create_layout(tmp_path, {})
    layout.config.write_text(f"[sync]\nmax_file_size = {value}\n", encoding="utf-8")

    with pytest.raises(
        ConfigError, match=r"max_file_size in .*config.toml is .*; use a whole number of bytes"
    ):
        load_config(layout, {})


@pytest.mark.parametrize("value", ["0", "-5", "big", "1.5", "1_0", "١٢"])
def test_a_bad_size_limit_in_the_environment_names_the_variable(value: str) -> None:
    with pytest.raises(
        ConfigError, match=rf"KARAZHAN_MAX_FILE_SIZE is {value!r}; use a whole number of bytes"
    ):
        load_config(Layout(Path("nowhere")), {"KARAZHAN_MAX_FILE_SIZE": value})


def test_the_embedding_model_is_auto_unless_the_file_or_the_environment_says_otherwise(
    tmp_path: Path,
) -> None:
    layout = create_layout(tmp_path, {})
    layout.config.write_text('[embedding]\nmodel = "none"\n', encoding="utf-8")

    assert load_config(Layout(tmp_path / "none"), {}).embedding_model == "auto"
    assert load_config(layout, {}).embedding_model == "none"
    for name in ("auto", *EMBEDDERS):
        assert load_config(layout, {"KARAZHAN_EMBEDDING_MODEL": name}).embedding_model == name
    assert load_config(layout, {"KARAZHAN_EMBEDDING_MODEL": ""}).embedding_model == "none"


@pytest.mark.parametrize("value", ['"bert"', '""', "3", '["hashing"]'])
def test_an_unknown_embedding_model_in_the_file_names_the_key_and_the_file(
    tmp_path: Path, value: str
) -> None:
    layout = create_layout(tmp_path, {})
    layout.config.write_text(f"[embedding]\nmodel = {value}\n", encoding="utf-8")

    with pytest.raises(ConfigError, match=r"model in .*config.toml is .*; use one of auto, none, "):
        load_config(layout, {})


def test_an_unknown_embedding_model_in_the_environment_names_the_variable() -> None:
    with pytest.raises(ConfigError, match=r"KARAZHAN_EMBEDDING_MODEL is 'bert'; use one of"):
        load_config(Layout(Path("nowhere")), {"KARAZHAN_EMBEDDING_MODEL": "bert"})


def test_a_store_that_is_not_a_table_is_an_error(tmp_path: Path) -> None:
    layout = create_layout(tmp_path, {})
    layout.config.write_text("store = 3\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="'store' must be a table"):
        load_config(layout, {})


def test_a_file_that_cannot_be_read_is_an_error(tmp_path: Path) -> None:
    layout = create_layout(tmp_path, {})
    layout.config.write_bytes(b"\xff\xfe")

    with pytest.raises(ConfigError, match=r"cannot read .*config.toml"):
        load_config(layout, {})


@pytest.mark.parametrize("value", ["fast", "WAL", ""])
def test_an_unknown_journal_mode_in_the_file_is_an_error(tmp_path: Path, value: str) -> None:
    layout = create_layout(tmp_path, {})
    layout.config.write_text(f'[store]\njournal_mode = "{value}"\n', encoding="utf-8")

    with pytest.raises(ConfigError, match=r"journal_mode in .* is .*; use one of"):
        load_config(layout, {})


def test_an_unknown_journal_mode_in_the_environment_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="KARAZHAN_JOURNAL_MODE is 'fast'; use one of"):
        load_config(Layout(tmp_path), {"KARAZHAN_JOURNAL_MODE": "fast"})


# The Python API: the Tower class and its results.


def check_named(report: DoctorReport, name: str) -> DoctorCheck:
    [check] = [check for check in report.checks if check.name == name]
    return check


def checks_of(report: DoctorReport) -> dict[str, str]:
    return {check.name: check.status for check in report.checks}


def test_the_public_names_are_the_ones_the_facade_lists() -> None:
    assert set(karazhan.__all__) == {
        "Difference",
        "DoctorCheck",
        "DoctorReport",
        "DocumentSection",
        "DocumentText",
        "EmbeddingReport",
        "EvalComparison",
        "EvalReport",
        "ExportResult",
        "KarazhanError",
        "MigrateResult",
        "PurgeReport",
        "PurgedDocument",
        "QuestionScore",
        "Redaction",
        "ReindexResult",
        "Scores",
        "SearchResult",
        "SearchResults",
        "SkippedFile",
        "SourceInfo",
        "SourceNotFoundError",
        "SourceSync",
        "Status",
        "SyncReport",
        "Tower",
        "TowerBusyError",
        "TowerNeedsMigrationError",
        "TowerNotFoundError",
        "__version__",
        "compare",
        "evaluate_set",
        "pull_benchmark",
        "pull_model",
    }
    assert all(hasattr(karazhan, name) for name in karazhan.__all__)
    assert issubclass(TowerNeedsMigrationError, KarazhanError)


def test_a_tower_is_created_then_opened_from_a_directory_below_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Tower.create(tmp_path) as created:
        assert created.path == tmp_path.resolve() / ".karazhan" / "tower.db"
    (tmp_path / "notes").mkdir()
    monkeypatch.chdir(tmp_path / "notes")

    with Tower.open() as opened:
        assert opened.path == created.path


def test_a_tower_is_created_in_the_current_directory_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    with Tower.create() as tower:
        assert tower.path.parent.parent == tmp_path.resolve()


def test_the_environment_names_the_tower_when_no_path_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Tower.create(tmp_path / "named").close()
    monkeypatch.setenv("KARAZHAN_TOWER", str(tmp_path / "named"))

    with Tower.open() as tower:
        assert tower.path.parent.parent == (tmp_path / "named").resolve()


def test_a_second_tower_and_a_missing_one_are_errors(tmp_path: Path) -> None:
    Tower.create(tmp_path).close()

    with pytest.raises(TowerExistsError):
        Tower.create(tmp_path)
    with pytest.raises(TowerNotFoundError):
        Tower.open(tmp_path / "elsewhere")


def test_an_environment_journal_mode_is_used_by_a_new_tower(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")

    with (
        Tower.create(tmp_path),
        closing(sqlite3.connect(tmp_path / ".karazhan" / "tower.db")) as raw,
    ):
        assert raw.execute("PRAGMA journal_mode").fetchone() == ("delete",)


def test_the_status_of_a_new_tower(tmp_path: Path) -> None:
    with Tower.create(tmp_path) as tower:
        status = tower.status()

    assert isinstance(status, Status)
    assert status.tower == tower.path
    assert (status.tower_schema_version, status.sources, status.documents) == (SCHEMA, 0, 0)
    assert status.passages == status.stale_documents == 0
    assert status.size_bytes >= tower.path.stat().st_size > 0
    assert status.fingerprint == {
        "parsers": {},
        "chunker": None,
        "tokenizer": None,
        "redaction": None,
        "embedding": None,
    }
    assert status.to_dict() == {
        "schema_version": 1,
        "tower": str(tower.path),
        "tower_schema_version": SCHEMA,
        "size_bytes": status.size_bytes,
        "sources": 0,
        "documents": 0,
        "passages": 0,
        "fingerprint": status.fingerprint,
        "stale_documents": 0,
        "vectors": 0,
        "truncated_vectors": 0,
        "stale_vectors": 0,
    }
    json.dumps(status.to_dict())


def test_the_size_counts_the_log_of_a_tower_in_use(tmp_path: Path) -> None:
    with Tower.create(tmp_path) as tower, closing(sqlite3.connect(tower.path)) as raw:
        raw.execute("PRAGMA wal_autocheckpoint = 0")
        raw.execute("UPDATE meta SET value = 'x' WHERE key = 'created_by'")
        raw.commit()
        log = tower.path.with_name("tower.db-wal")

        assert tower.status().size_bytes == tower.path.stat().st_size + log.stat().st_size


def test_a_result_cannot_be_changed(tmp_path: Path) -> None:
    with Tower.create(tmp_path) as tower:
        status = tower.status()

    with pytest.raises(dataclasses.FrozenInstanceError):
        status.sources = 3  # type: ignore[misc]


def test_a_doctor_report_of_a_sound_tower(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_moroes, "network_filesystem", lambda _path: None)
    with Tower.create(tmp_path) as tower:
        report = tower.doctor()

    assert [check.name for check in report.checks] == [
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
    assert report.ok
    assert checks_of(report) == {
        "sqlite": "ok",
        "schema": "ok",
        "integrity": "ok",
        "orphans": "ok",
        "index": "ok",
        "vectors": "skip",
        "meta": "ok",
        "journal": "ok",
        "permissions": "skip" if sys.platform == "win32" else "ok",
        "location": "skip" if sys.platform == "darwin" else "ok",
    }
    assert "with FTS5 (minimum 3.37.2)" in check_named(report, "sqlite").detail
    document = report.to_dict()
    assert document["schema_version"] == 1
    assert document["ok"] is True
    assert document["checks"] == [
        {"name": c.name, "status": c.status, "detail": c.detail} for c in report.checks
    ]
    assert "ENABLE_FTS5" in document["sqlite_compile_options"]  # type: ignore[operator]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files inherit the folder's ACLs")
def test_a_tower_others_can_read_is_a_warning_not_a_failure(tmp_path: Path) -> None:
    with Tower.create(tmp_path) as tower:
        tower.path.chmod(0o644)

        report = tower.doctor()

    assert checks_of(report)["permissions"] == "warn"
    assert check_named(report, "permissions").detail == f"{tower.path} has mode 0o644"
    assert report.ok


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files inherit the folder's ACLs")
def test_a_tower_directory_others_can_search_is_a_warning_too(tmp_path: Path) -> None:
    with Tower.create(tmp_path) as tower:
        tower.path.parent.chmod(0o755)

        report = tower.doctor()

    assert checks_of(report)["permissions"] == "warn"
    assert check_named(report, "permissions").detail == f"{tower.path.parent} has mode 0o755"
    assert report.ok


def test_permissions_are_not_checked_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Tower.create(tmp_path) as tower:
        monkeypatch.setattr(_moroes, "network_filesystem", lambda _path: None)
        monkeypatch.setattr(sys, "platform", "win32")

        check = check_named(tower.doctor(), "permissions")

    assert (check.name, check.status, check.detail) == (
        "permissions",
        "skip",
        "not checked on Windows",
    )


@pytest.mark.parametrize(("journal", "wal"), [("wal", "on, which"), ("delete", "off")])
def test_a_network_file_system_is_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, journal: str, wal: str
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(_moroes, "network_filesystem", lambda _path: "nfs")
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", journal)
    with Tower.create(tmp_path) as tower:
        report = tower.doctor()

    location = check_named(report, "location")
    assert location.status == "warn"
    assert f"is a network file system (nfs); write-ahead logging is {wal}" in location.detail
    assert report.ok


def test_the_location_is_not_checked_on_macos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Tower.create(tmp_path) as tower:
        monkeypatch.setattr(sys, "platform", "darwin")

        check = check_named(tower.doctor(), "location")

    assert (check.status, check.detail) == ("skip", "not checked on macOS")


def test_a_row_without_a_parent_fails_the_doctor(tmp_path: Path) -> None:
    with Tower.create(tmp_path) as tower, closing(sqlite3.connect(tower.path)) as raw:
        raw.execute(INSERT_DOCUMENT, (2, 99, "y.md"))
        raw.commit()

        report = tower.doctor()

    assert checks_of(report)["orphans"] == "fail"
    assert check_named(report, "orphans").detail == "foreign_key_check: 1 rows with no parent"
    assert not report.ok
    assert report.to_dict()["ok"] is False


def test_a_damaged_tower_fails_the_integrity_check_and_skips_the_orphan_scan(
    tmp_path: Path,
) -> None:
    damaged_tower(tmp_path)

    with Tower.open(tmp_path) as tower:
        report = tower.doctor()

    assert checks_of(report)["integrity"] == "fail"
    assert check_named(report, "integrity").detail.startswith("integrity_check: ")
    assert checks_of(report)["orphans"] == "skip"
    assert checks_of(report)["index"] == "skip"
    assert not report.ok


def test_an_export_is_a_tower_and_the_source_keeps_going(tmp_path: Path) -> None:
    destination = tmp_path / "copy" / "notes.db"
    destination.parent.mkdir()
    with Tower.create(tmp_path / "source") as tower:
        result = tower.export(destination)

        assert tower.status().tower_schema_version == SCHEMA

    assert isinstance(result, ExportResult)
    assert result.path == destination
    assert result.size_bytes == destination.stat().st_size > 0
    assert result.to_dict() == {
        "schema_version": 1,
        "path": str(destination),
        "size_bytes": result.size_bytes,
    }
    other = create_layout(tmp_path / "other", {})
    destination.replace(other.database)
    with Tower.open(tmp_path / "other") as copy:
        assert copy.status().tower_schema_version == SCHEMA


def test_an_export_does_not_overwrite(tmp_path: Path) -> None:
    taken = tmp_path / "taken.db"
    taken.write_text("precious")

    with Tower.create(tmp_path / "source") as tower, pytest.raises(KarazhanError, match="exists"):
        tower.export(taken)

    assert taken.read_text() == "precious"


def test_a_second_writer_is_told_to_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout = create_layout(tmp_path, {})
    layout.database.write_bytes(LATEST_FIXTURE.read_bytes())
    add_next_migration(monkeypatch)
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)

    with Tower.open(tmp_path) as tower:
        with (
            writing(layout, "auto"),
            pytest.raises(TowerBusyError, match="another process is using this tower"),
        ):
            tower.migrate()

        assert tower.migrate().to_version == NEXT_SCHEMA


def test_an_export_does_not_wait_for_a_writer(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path, "wal")
    destination = tmp_path / "x.db"

    with Tower.open(tmp_path) as tower, writing(layout, "wal") as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE meta SET value = 'uncommitted' WHERE key = 'created_by'")

        assert tower.export(destination).size_bytes > 0
        writer.execute("ROLLBACK")

    assert destination.is_file()


def test_an_export_changes_nothing_in_the_tower(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path)
    with closing(sqlite3.connect(layout.database)) as raw:
        raw.execute("UPDATE meta SET value = 'karazhan 0.0.1' WHERE key = 'last_written_by'")
        raw.commit()
    before = layout.database.read_bytes()

    with Tower.open(tmp_path) as tower:
        tower.export(tmp_path / "x.db")

    assert layout.database.read_bytes() == before


def test_a_closed_tower_raises_a_clear_error(tmp_path: Path) -> None:
    tower = Tower.create(tmp_path)
    tower.close()
    tower.close()

    for call in (
        tower.status,
        tower.doctor,
        tower.migrate,
        lambda: tower.export(tmp_path / "x"),
        lambda: tower.read("docs/a.md"),
    ):
        with pytest.raises(KarazhanError, match="is closed"):
            call()


def test_a_tower_that_is_current_is_not_migrated(tmp_path: Path) -> None:
    with Tower.create(tmp_path) as tower:
        result = tower.migrate()

    assert isinstance(result, MigrateResult)
    assert (result.from_version, result.to_version, result.backup) == (SCHEMA, SCHEMA, None)
    assert result.to_dict() == {
        "schema_version": 1,
        "tower": str(tower.path),
        "from_version": SCHEMA,
        "to_version": SCHEMA,
        "backup": None,
        "journal_switch": None,
    }
    assert not (tmp_path / ".karazhan" / "backups").exists()


def test_an_older_tower_opens_and_only_migrates_until_it_is_migrated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = create_layout(tmp_path, {})
    layout.database.write_bytes(LATEST_FIXTURE.read_bytes())
    add_next_migration(monkeypatch)

    with Tower.open(tmp_path) as tower:
        for call in (tower.status, tower.doctor, lambda: tower.export(tmp_path / "x.db")):
            with pytest.raises(TowerNeedsMigrationError, match='"karazhan migrate"'):
                call()
        result = tower.migrate()
        assert tower.status().tower_schema_version == NEXT_SCHEMA

    assert (result.from_version, result.to_version) == (SCHEMA, NEXT_SCHEMA)
    assert result.backup is not None
    assert result.backup.is_file()
    assert result.to_dict()["backup"] == str(result.backup)


# Switching the journal mode of a tower that is open elsewhere.


def mode_of(layout: Layout) -> str:
    with closing(sqlite3.connect(layout.database)) as raw:
        return str(raw.execute("PRAGMA journal_mode").fetchone()[0])


def test_an_explicit_delete_mode_switches_a_wal_tower_on_the_towers_own_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = old_tower(tmp_path, monkeypatch, "wal")
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")

    with Tower.open(tmp_path) as tower:
        assert tower.migrate().to_version == NEXT_SCHEMA

    assert mode_of(layout) == "delete"


def test_an_explicit_mode_that_another_process_prevents_is_a_busy_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = old_tower(tmp_path, monkeypatch, "wal")
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)

    with closing(sqlite3.connect(layout.database)) as other, Tower.open(tmp_path) as tower:
        other.execute("SELECT count(*) FROM meta").fetchall()  # another process, reading

        with pytest.raises(TowerBusyError, match="cannot switch the tower to journal_mode delete"):
            tower.migrate()
        assert tower.path.exists()

    assert mode_of(layout) == "wal"
    assert not layout.backups.exists()


def test_auto_keeps_the_mode_and_warns_when_another_process_prevents_a_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    layout = old_tower(tmp_path, monkeypatch, "wal")
    monkeypatch.setattr(_moroes, "network_filesystem", lambda _path: "nfs")
    monkeypatch.setattr(_moroes, "BUSY_TIMEOUT_SECONDS", 0.05)

    with closing(sqlite3.connect(layout.database)) as other, Tower.open(tmp_path) as tower:
        other.execute("SELECT count(*) FROM meta").fetchall()
        result = tower.migrate()

    assert result.to_version == NEXT_SCHEMA
    assert mode_of(layout) == "wal"
    assert [record.getMessage() for record in caplog.records] == [
        "the tower stays in wal mode: another process has it open"
    ]


def test_a_migrated_tower_still_has_its_meta_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_tower(tmp_path, monkeypatch)

    with Tower.open(tmp_path) as tower:
        tower.migrate()
        status = tower.status()

    assert status.tower_schema_version == NEXT_SCHEMA
    with closing(sqlite3.connect(tower.path)) as raw:
        keys = {row[0] for row in raw.execute("SELECT key FROM meta")}
    assert keys == {"created_at", "created_by", "last_written_by", "fingerprint"}


def test_the_creation_result_is_the_init_document(tmp_path: Path) -> None:
    with Tower.create(tmp_path) as tower:
        result = CreateResult(tower.path)

    assert result.to_dict() == {"schema_version": 1, "tower": str(tower.path)}


def test_a_changed_journal_mode_reaches_an_existing_tower_through_migrate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_moroes, "network_filesystem", lambda _path: None)
    with Tower.create(tmp_path) as created:
        created.path.parent.joinpath("config.toml").write_text(
            '[store]\njournal_mode = "delete"\n', encoding="utf-8"
        )

    with Tower.open(tmp_path) as tower:
        warned = tower.doctor()
        migrated = tower.migrate()
        after = tower.doctor()
        again = tower.migrate()

    assert check_named(warned, "journal").status == "warn"
    assert check_named(warned, "journal").detail == (
        'wal, but the configuration asks for delete; run "karazhan migrate" to switch'
    )
    assert warned.ok
    assert (migrated.from_version, migrated.to_version, migrated.backup) == (
        SCHEMA,
        SCHEMA,
        None,
    )
    assert migrated.journal_switch == ("wal", "delete")
    assert migrated.to_dict()["journal_switch"] == {"from": "wal", "to": "delete"}
    assert (check_named(after, "journal").status, check_named(after, "journal").detail) == (
        "ok",
        "delete",
    )
    assert again.journal_switch is None


def test_auto_resolves_to_a_rollback_journal_on_a_network_file_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with Tower.create(tmp_path) as tower:  # a local disk: write-ahead logging
        monkeypatch.setattr(_moroes, "network_filesystem", lambda _path: "nfs")

        warned = tower.doctor()
        migrated = tower.migrate()

    assert check_named(warned, "journal").detail.startswith(
        "wal, but the configuration asks for delete"
    )
    assert migrated.journal_switch == ("wal", "delete")


def test_a_migrate_that_changes_nothing_writes_nothing(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path, "wal")
    with closing(sqlite3.connect(layout.database)) as raw:
        raw.execute("UPDATE meta SET value = 'karazhan 0.0.1' WHERE key = 'last_written_by'")
        raw.commit()
    layout.config.write_text('[store]\njournal_mode = "wal"\n', encoding="utf-8")

    with Tower.open(tmp_path) as tower:
        result = tower.migrate()

    assert result.journal_switch is None
    with closing(sqlite3.connect(layout.database)) as raw:
        assert raw.execute("SELECT value FROM meta WHERE key = 'last_written_by'").fetchone() == (
            "karazhan 0.0.1",
        )


# Damaged meta rows.


def damage_meta(tower: Tower, statement: str) -> None:
    with closing(sqlite3.connect(tower.path)) as raw:
        raw.execute(statement)
        raw.commit()


@pytest.mark.parametrize(
    ("statement", "detail"),
    [
        ("DELETE FROM meta WHERE key = 'fingerprint'", "no 'fingerprint' row"),
        ("DELETE FROM meta WHERE key = 'created_at'", "no 'created_at' row"),
        (
            "UPDATE meta SET value = 'not json' WHERE key = 'fingerprint'",
            "the 'fingerprint' row is damaged: Expecting value",
        ),
        (
            "UPDATE meta SET value = '[1]' WHERE key = 'fingerprint'",
            "the 'fingerprint' row is damaged: it is not a JSON object",
        ),
    ],
)
def test_a_damaged_meta_row_fails_the_doctor(tmp_path: Path, statement: str, detail: str) -> None:
    with Tower.create(tmp_path) as tower:
        damage_meta(tower, statement)

        report = tower.doctor()

    assert check_named(report, "meta").status == "fail"
    assert detail in check_named(report, "meta").detail
    assert not report.ok


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        ("DELETE FROM meta WHERE key = 'fingerprint'", "has no 'fingerprint' row in meta"),
        (
            "UPDATE meta SET value = 'not json' WHERE key = 'fingerprint'",
            "has a damaged 'fingerprint' row in meta: Expecting value",
        ),
        (
            "UPDATE meta SET value = '3' WHERE key = 'fingerprint'",
            "has a damaged 'fingerprint' row in meta: it is not a JSON object",
        ),
    ],
)
def test_a_damaged_fingerprint_is_an_error_naming_the_tower_not_a_crash(
    tmp_path: Path, statement: str, message: str
) -> None:
    with Tower.create(tmp_path) as tower:
        damage_meta(tower, statement)

        with pytest.raises(KarazhanError, match=re.escape(message)) as failure:
            tower.status()

    assert str(tower.path) in str(failure.value)


def test_the_meta_check_is_skipped_after_a_failed_integrity_check(tmp_path: Path) -> None:
    damaged_tower(tmp_path)

    with Tower.open(tmp_path) as tower:
        report = tower.doctor()

    assert (check_named(report, "meta").status, check_named(report, "orphans").status) == (
        "skip",
        "skip",
    )


# Under auto a rollback journal is accepted; "wal" is how a tower is moved into write-ahead logging.


def test_auto_accepts_a_rollback_journal_and_migrate_leaves_it_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_moroes, "network_filesystem", lambda _path: None)
    layout = fresh_tower(tmp_path, "delete")
    with closing(sqlite3.connect(layout.database)) as raw:
        raw.execute("UPDATE meta SET value = 'karazhan 0.0.1' WHERE key = 'last_written_by'")
        raw.commit()
    before = layout.database.read_bytes()

    with Tower.open(tmp_path) as tower:
        report = tower.doctor()
        result = tower.migrate()

    assert (check_named(report, "journal").status, check_named(report, "journal").detail) == (
        "ok",
        'delete (write-ahead logging is not in use; journal_mode = "wal" turns it on)',
    )
    assert result.journal_switch is None
    assert layout.database.read_bytes() == before


def test_an_explicit_wal_moves_a_rollback_tower_into_write_ahead_logging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = fresh_tower(tmp_path, "delete")
    layout.config.write_text('[store]\njournal_mode = "wal"\n', encoding="utf-8")

    with Tower.open(tmp_path) as tower:
        warned = check_named(tower.doctor(), "journal")
        result = tower.migrate()
        settled = check_named(tower.doctor(), "journal")

    assert warned.status == "warn"
    assert result.journal_switch == ("delete", "wal")
    assert (settled.status, settled.detail) == ("ok", "wal")


def test_a_missing_meta_table_fails_one_check_and_the_others_still_report(tmp_path: Path) -> None:
    with Tower.create(tmp_path) as tower:
        damage_meta(tower, "DROP TABLE meta")

        report = tower.doctor()

    assert (check_named(report, "meta").status, check_named(report, "meta").detail) == (
        "fail",
        "no meta table",
    )
    assert [check.name for check in report.checks][:4] == [
        "sqlite",
        "schema",
        "integrity",
        "orphans",
    ]
    assert check_named(report, "integrity").status == "ok"
    assert len(report.checks) == 10
    assert not report.ok


# A tower opened read-only.


def library(root: Path) -> Path:
    """A synced tower in ``root`` with the source ``docs`` beside it; returns that folder."""
    docs = root.parent / "docs"
    write_files(docs, {"a.md": "# Alpha\n\nzebra text\n"})
    with Tower.create(root) as tower:
        tower.add_source(docs)
        tower.sync()
    return docs


def tower_files(layout: Layout) -> dict[str, bytes]:
    """The files of the tower's folder, but the index of the log, which a reader writes to."""
    return {
        path.name: path.read_bytes()
        for path in layout.directory.iterdir()
        if path.is_file() and not path.name.endswith("-shm")
    }


def test_a_read_only_tower_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    docs = library(tmp_path / "tower")
    golden = tmp_path / "golden.jsonl"
    golden.write_text('{"id": "z", "question": "zebra", "answers": [{"path": "a.md"}]}\n')
    write_files(docs, {"b.md": "new\n"})

    with Tower.open(tmp_path / "tower", read_only=True) as tower:
        assert tower.status().documents == 1
        assert [source.name for source in tower.sources()] == ["docs"]
        assert [found.citation for found in tower.search("zebra")] == ["docs/a.md:1-3"]
        assert tower.read("docs/a.md").title == "Alpha"
        assert tower.evaluate(golden).overall.recall_at_10 == 1
        assert tower.sync(dry_run=True).added == 1
        assert tower.purge(source="docs", dry_run=True).passages == 1
        assert tower.migrate().backup is None  # nothing to do
        report = tower.doctor()  # its index check makes a temporary table
        assert report.ok, report
        assert checks_of(report)["index"] == "ok"
        # And query_only is back on after it.
        with pytest.raises(KarazhanError, match="is open read-only"):
            tower.reindex()


@pytest.mark.parametrize(
    "write",
    [
        lambda tower, other: tower.sync(),
        lambda tower, other: tower.add_source(other),
        lambda tower, other: tower.move_source("docs", other),
        lambda tower, other: tower.remove_source("docs"),
        lambda tower, other: tower.purge(source="docs"),
        lambda tower, other: tower.purge(text="zebra"),
        lambda tower, other: tower.reindex(),
        lambda tower, other: tower.export(other / "copy.db"),
    ],
    ids=["sync", "add", "move", "remove", "purge-source", "purge-text", "reindex", "export"],
)
def test_a_read_only_tower_refuses_to_write_before_it_touches_anything(
    tmp_path: Path, write: Callable[[Tower, Path], object]
) -> None:
    library(tmp_path / "tower")
    layout = Layout((tmp_path / "tower").resolve())
    layout.write_lock.unlink()
    other = tmp_path / "other"
    other.mkdir()

    with Tower.open(tmp_path / "tower", read_only=True) as tower:
        tower.status()  # a log of write-ahead logging is there from here on
        before = tower_files(layout)
        with pytest.raises(KarazhanError) as raised:
            write(tower, other)

        assert str(raised.value) == (
            f"the tower {layout.database} is open read-only; open it without read_only=True to"
            " do this"
        )
        assert tower_files(layout) == before
    assert list(other.iterdir()) == []


@pytest.mark.parametrize("older", [False, True], ids=["journal-mode", "schema"])
def test_a_read_only_tower_refuses_a_migration_that_has_something_to_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, older: bool
) -> None:
    if older:
        layout = old_tower(tmp_path, monkeypatch)
    else:
        layout = fresh_tower(tmp_path, "delete")
        monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "wal")
    before = tower_files(layout)

    with (
        Tower.open(tmp_path, read_only=True) as tower,
        pytest.raises(KarazhanError, match="is open read-only"),
    ):
        tower.migrate()

    assert tower_files(layout) == before


def test_a_path_with_the_characters_of_a_uri_is_opened_as_it_is(tmp_path: Path) -> None:
    # Windows takes no "?" in a file name.
    name = "a b #%41" + ("" if sys.platform == "win32" else " ?mode=rw&x=1")
    library(tmp_path / name)

    with Tower.open(tmp_path / name, read_only=True) as tower:
        assert tower.path.parent.parent.name == name
        assert tower.status().documents == 1
        with pytest.raises(KarazhanError, match="is open read-only"):
            tower.reindex()


@pytest.mark.parametrize("journal_mode", ["wal", "delete"])
def test_a_read_only_tower_sees_what_is_written_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, journal_mode: str
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", journal_mode)
    monkeypatch.setenv("KARAZHAN_EMBEDDING_MODEL", "hashing")
    docs = library(tmp_path / "tower")

    def found(tower: Tower) -> list[str]:
        return sorted(result.path for result in tower.search("zebra", mode="vector"))

    with Tower.open(tmp_path / "tower", read_only=True) as reader:
        assert found(reader) == ["a.md"]

        write_files(docs, {"b.md": "a zebra again\n"})
        with Tower.open(tmp_path / "tower") as writer:
            writer.sync()
        assert found(reader) == ["a.md", "b.md"]

        with Tower.open(tmp_path / "tower") as writer:
            writer.purge(path="a.md")
        assert found(reader) == ["b.md"]


def test_a_read_only_tower_follows_a_switch_into_write_ahead_logging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "delete")
    docs = library(tmp_path / "tower")

    with Tower.open(tmp_path / "tower", read_only=True) as reader:
        assert len(reader.search("zebra")) == 1
        monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", "wal")
        write_files(docs, {"b.md": "a zebra again\n"})
        with Tower.open(tmp_path / "tower") as writer:
            assert writer.migrate().journal_switch == ("delete", "wal")
            writer.sync()

        assert len(reader.search("zebra")) == 2


def test_a_write_ahead_tower_with_no_log_beside_it_opens_read_only(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path, "wal")
    assert sorted(path.name for path in layout.directory.glob("tower.db*")) == ["tower.db"]

    with Tower.open(tmp_path, read_only=True) as tower:
        assert tower.status().documents == 0


# Rows enough that SQLite writes pages to the file before the commit; then it waits to be killed.
STOPPED_WRITER = """\
import sqlite3, sys, time
writer = sqlite3.connect(sys.argv[1], isolation_level=None)
writer.execute("PRAGMA cache_size = 1")
writer.execute("BEGIN IMMEDIATE")
writer.executemany("INSERT INTO meta VALUES (?, ?)", [(str(n), "x" * 500) for n in range(3000)])
if sys.argv[2] == "wal":
    writer.execute("COMMIT")
print("written", flush=True)
time.sleep(60)
"""


def kill_a_writer(layout: Layout, journal_mode: str) -> None:
    with subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", STOPPED_WRITER, str(layout.database), journal_mode],
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            assert process.stdout is not None
            assert process.stdout.readline() == "written\n"
        finally:
            process.kill()


def test_the_log_a_killed_writer_left_is_read_by_a_read_only_tower(tmp_path: Path) -> None:
    layout = fresh_tower(tmp_path, "wal")
    kill_a_writer(layout, "wal")
    assert layout.database.with_name("tower.db-wal").stat().st_size > 0

    with Tower.open(tmp_path, read_only=True) as tower:
        assert checks_of(tower.doctor())["integrity"] == "ok"


def test_a_journal_a_killed_writer_left_names_the_remedy_which_recovers_the_tower(
    tmp_path: Path,
) -> None:
    layout = fresh_tower(tmp_path, "delete")
    remedy = 'a writer stopped before it finished; run "karazhan status" once to recover it'

    with Tower.open(tmp_path, read_only=True) as opened_before:
        kill_a_writer(layout, "delete")

        with pytest.raises(KarazhanError, match=re.escape(remedy)):
            opened_before.status()
        with pytest.raises(KarazhanError, match=re.escape(remedy)):
            Tower.open(tmp_path, read_only=True)

        with Tower.open(tmp_path) as tower:  # what the command does
            tower.status()
        assert opened_before.status().documents == 0


@pytest.mark.parametrize("read_only", [False, True])
def test_a_tower_that_a_newer_karazhan_migrated_meanwhile_is_refused(
    tmp_path: Path, read_only: bool
) -> None:
    layout = fresh_tower(tmp_path)

    with Tower.open(tmp_path, read_only=read_only) as tower:
        tower.status()
        with closing(sqlite3.connect(layout.database)) as newer:
            newer.execute(f"PRAGMA user_version = {NEXT_SCHEMA}")
        with pytest.raises(TowerTooNewError) as at_open:
            Tower.open(tmp_path)

        for call in (tower.status, tower.sync, tower.migrate, lambda: tower.search("x")):
            with pytest.raises(TowerTooNewError) as raised:
                call()
            assert str(raised.value) == str(at_open.value)
