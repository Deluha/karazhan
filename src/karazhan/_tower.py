"""The tower's place on disk: its layout, how it is found and how it is configured."""

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from karazhan._errors import ConfigError, TowerExistsError, TowerNotFoundError

DIRECTORY_NAME = ".karazhan"
TOWER_ENV = "KARAZHAN_TOWER"
JOURNAL_MODE_ENV = "KARAZHAN_JOURNAL_MODE"
JOURNAL_MODES = ("auto", "wal", "delete")
DEFAULT_JOURNAL_MODE = "auto"

GITIGNORE = """\
# A tower holds the text of the files it indexes, which can be private: never commit it.
*
"""

CONFIG_TEMPLATE = """\
# Karazhan tower configuration. An environment variable or a flag overrides a key set here.
[store]
# "auto" uses write-ahead logging, and a rollback journal where the location does not support it.
journal_mode = "auto"
"""


@dataclass(frozen=True)
class Layout:
    """Where the files of a tower are, from the directory that holds ``.karazhan/``."""

    root: Path

    @property
    def directory(self) -> Path:
        return self.root / DIRECTORY_NAME

    @property
    def database(self) -> Path:
        return self.directory / "tower.db"

    @property
    def config(self) -> Path:
        return self.directory / "config.toml"

    @property
    def write_lock(self) -> Path:
        return self.directory / "write.lock"

    @property
    def backups(self) -> Path:
        return self.directory / "backups"

    @property
    def gitignore(self) -> Path:
        return self.directory / ".gitignore"


def _chosen_root(path: Path | None, environ: Mapping[str, str]) -> Path | None:
    """The directory named by the flag, else by ``KARAZHAN_TOWER``; None when neither is given."""
    if path is not None:
        return path.resolve()
    named = environ.get(TOWER_ENV)
    return Path(named).resolve() if named else None


def find_layout(path: Path | None, environ: Mapping[str, str]) -> Layout:
    """Find the tower: the given directory, else ``KARAZHAN_TOWER``, else the nearest above."""
    chosen = _chosen_root(path, environ)
    if chosen is not None:
        layout = Layout(chosen)
        if not layout.database.is_file():
            raise TowerNotFoundError(f'tower not found in {chosen}; run "karazhan init" there')
        return layout
    start = Path.cwd().resolve()
    for directory in (start, *start.parents):
        layout = Layout(directory)
        if layout.database.is_file():
            return layout
    raise TowerNotFoundError(f'tower not found in {start} or its parents; run "karazhan init"')


def create_layout(path: Path | None, environ: Mapping[str, str]) -> Layout:
    """Create ``.karazhan/`` with its ignore file and configuration in the chosen directory.

    The directory is the given one, else ``KARAZHAN_TOWER``, else the current one. A file already
    there is kept, so a configuration written before ``init`` survives it.
    """
    layout = Layout(_chosen_root(path, environ) or Path.cwd().resolve())
    if layout.database.exists():
        raise TowerExistsError(f"a tower already exists in {layout.directory}")
    layout.directory.mkdir(exist_ok=True)
    # Not mkdir(mode=...): the umask would apply, and the directory may exist already.
    layout.directory.chmod(0o700)
    for file, text in ((layout.gitignore, GITIGNORE), (layout.config, CONFIG_TEMPLATE)):
        if not file.exists():
            file.write_text(text, encoding="utf-8")
    return layout


@dataclass(frozen=True)
class Config:
    """The settings of a tower, after the flag, the environment, the file and the defaults."""

    journal_mode: str


def _read_file(layout: Layout) -> str | None:
    """The ``journal_mode`` the file sets, None when it sets none; an unknown key is an error."""
    try:
        text = layout.config.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"cannot read {layout.config}: {error}") from error
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{layout.config} is not valid TOML: {error}") from error
    unknown = [key for key in document if key != "store"]
    store = document.get("store", {})
    if not isinstance(store, dict):
        raise ConfigError(f"{layout.config}: 'store' must be a table")
    unknown += [f"store.{key}" for key in store if key != "journal_mode"]
    if unknown:
        raise ConfigError(f"unknown configuration key {unknown[0]!r} in {layout.config}")
    if "journal_mode" not in store:
        return None
    return _journal_mode(store["journal_mode"], f"journal_mode in {layout.config}")


def _journal_mode(value: object, where: str) -> str:
    if value not in JOURNAL_MODES:
        choices = ", ".join(JOURNAL_MODES)
        raise ConfigError(f"{where} is {value!r}; use one of {choices}")
    return str(value)


def load_config(layout: Layout, environ: Mapping[str, str]) -> Config:
    """Read the configuration: the environment overrides the file, the file the defaults.

    Phase 3 has one key and, as decided at its sign-off, no flag for it; a flag would come first.
    """
    # Read the file first: a bad file is an error whatever the environment says.
    from_file = _read_file(layout)
    from_environment = environ.get(JOURNAL_MODE_ENV)
    if from_environment:
        return Config(journal_mode=_journal_mode(from_environment, JOURNAL_MODE_ENV))
    return Config(journal_mode=from_file or DEFAULT_JOURNAL_MODE)
