"""The tower's layout, its discovery and its configuration."""

import stat
import sys
import tomllib
from pathlib import Path

import pytest

from karazhan._errors import ConfigError, TowerExistsError, TowerNotFoundError
from karazhan._tower import (
    CONFIG_TEMPLATE,
    GITIGNORE,
    Layout,
    create_layout,
    find_layout,
    load_config,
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

    assert tomllib.loads(CONFIG_TEMPLATE) == {"store": {"journal_mode": "auto"}}
    assert load_config(layout, {}).journal_mode == "auto"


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
