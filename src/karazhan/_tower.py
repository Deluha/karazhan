"""The tower's place on disk: its layout, how it is found and how it is configured."""

import logging
import os
import stat
import sys
import tomllib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Self

from karazhan import _aran, _chess, _curator, _medivh, _moroes, _sources
from karazhan._aran import EmbeddingReport
from karazhan._chess import EvalReport
from karazhan._curator import SourceSync
from karazhan._embedders import EMBEDDERS
from karazhan._errors import (
    JSON_SCHEMA_VERSION,
    ConfigError,
    KarazhanError,
    TowerExistsError,
    TowerNotFoundError,
    is_utf8,
    printable,
    reason,
)
from karazhan._medivh import DocumentText, SearchResults
from karazhan._rerankers import RERANKERS, Reranker

logger = logging.getLogger(__name__)

PathLike = str | os.PathLike[str]

# How an answer's document that is not in the user's tower is reported, and the remedy.
_NOT_IN_TOWER = 'which the tower does not have; check the path, or run "karazhan sync"'

DIRECTORY_NAME = ".karazhan"
BACKUPS_NAME = "backups"
TOWER_ENV = "KARAZHAN_TOWER"
JOURNAL_MODE_ENV = "KARAZHAN_JOURNAL_MODE"
JOURNAL_MODES = ("auto", "wal", "delete")
DEFAULT_JOURNAL_MODE = "auto"
MAX_FILE_SIZE_ENV = "KARAZHAN_MAX_FILE_SIZE"
DEFAULT_MAX_FILE_SIZE = 1024**2
EMBEDDING_MODEL_ENV = "KARAZHAN_EMBEDDING_MODEL"
RERANKER_ENV = "KARAZHAN_RERANKER"

GITIGNORE = """\
# A tower holds the text of the files it indexes, which can be private: never commit it.
*
"""

CONFIG_TEMPLATE = f"""\
# Karazhan tower configuration. An environment variable or a flag overrides a key set here.
[store]
# "auto" starts in write-ahead logging and moves to a rollback journal on a network drive, not back.
# Set "wal" or "delete" by hand; "karazhan migrate" applies a change.
journal_mode = "auto"

[sync]
# The largest file, in bytes, that a sync reads; a larger one is skipped and reported.
max_file_size = {DEFAULT_MAX_FILE_SIZE}

[embedding]
# What a sync embeds passages with: "auto" (the default model, once "karazhan model pull" has
# fetched it and the embeddings extra is installed), "none", or the name of a model.
model = "{_aran.AUTO}"

[search]
# What reorders the best passages of a search: "none", or the name of a reranker. No reranking
# model is bundled.
reranker = "{_aran.NONE}"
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
    def staging(self) -> Path:
        """Where ``init`` builds a tower before it moves it into place."""
        return self.directory / "tower.db.new"

    @property
    def backups(self) -> Path:
        return self.directory / BACKUPS_NAME

    @property
    def gitignore(self) -> Path:
        return self.directory / ".gitignore"


def _chosen_root(path: Path | None, environ: Mapping[str, str]) -> Path | None:
    """The directory named by the flag, else by ``KARAZHAN_TOWER``; None when neither is given."""
    if path is not None:
        return path.resolve()
    named = environ.get(TOWER_ENV)
    return Path(named).resolve() if named else None


def _has_tower(layout: Layout) -> bool:
    """Whether ``tower.db`` is a file here.

    Not ``Path.is_file``, which swallows a permission error on some Python versions: a directory
    this user may not search is an error to report, not a place without a tower.
    """
    try:
        return stat.S_ISREG(os.stat(layout.database).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as error:
        raise KarazhanError(f"cannot look for a tower in {layout.root}: {reason(error)}") from error


def _current_directory() -> Path:
    try:
        return Path.cwd().resolve()
    except OSError as error:  # the directory was removed under the process
        raise KarazhanError(f"the current directory no longer exists ({reason(error)})") from error


def find_layout(path: Path | None, environ: Mapping[str, str]) -> Layout:
    """Find the tower: the given directory, else ``KARAZHAN_TOWER``, else the nearest above."""
    chosen = _chosen_root(path, environ)
    if chosen is not None:
        layout = Layout(chosen)
        if not _has_tower(layout):
            raise TowerNotFoundError(f'tower not found in {chosen}; run "karazhan init" there')
        return layout
    start = _current_directory()
    for directory in (start, *start.parents):
        layout = Layout(directory)
        if _has_tower(layout):
            return layout
    raise TowerNotFoundError(f'tower not found in {start} or its parents; run "karazhan init"')


def create_layout(path: Path | None, environ: Mapping[str, str]) -> Layout:
    """Create ``.karazhan/`` with its ignore file and configuration in the chosen directory.

    The directory is the given one, else ``KARAZHAN_TOWER``, else the current one. A file already
    there is kept, so a configuration written before ``init`` survives it.
    """
    layout = Layout(_chosen_root(path, environ) or _current_directory())
    if _has_tower(layout):
        raise TowerExistsError(layout.directory)
    try:
        layout.directory.mkdir(parents=True, exist_ok=True)
        # Not mkdir(mode=...): the umask would apply, and the directory may exist already.
        layout.directory.chmod(0o700)
        for file, text in ((layout.gitignore, GITIGNORE), (layout.config, CONFIG_TEMPLATE)):
            if not file.exists():
                file.write_text(text, encoding="utf-8")
    except OSError as error:
        raise KarazhanError(f"cannot create {layout.directory}: {reason(error)}") from error
    return layout


@dataclass(frozen=True)
class Config:
    """The settings of a tower, after the flag, the environment, the file and the defaults."""

    journal_mode: str
    max_file_size: int = DEFAULT_MAX_FILE_SIZE
    embedding_model: str = _aran.AUTO
    reranker: str = _aran.NONE


@dataclass(frozen=True)
class _FileSettings:
    """What ``config.toml`` sets: None for a key it leaves out."""

    journal_mode: str | None = None
    max_file_size: int | None = None
    embedding_model: str | None = None
    reranker: str | None = None


def _table(
    document: Mapping[str, object], name: str, keys: tuple[str, ...], config: Path
) -> dict[str, object]:
    """The table ``name`` of the file; a key not among ``keys`` is an error."""
    table = document.get(name, {})
    if not isinstance(table, dict):
        raise ConfigError(f"{config}: {name!r} must be a table")
    for key in table:
        if key not in keys:
            raise ConfigError(f"unknown configuration key '{name}.{key}' in {config}")
    return table


def _read_file(layout: Layout) -> _FileSettings:
    """The settings the file makes; an unknown key is an error."""
    try:
        text = layout.config.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _FileSettings()
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"cannot read {layout.config}: {error}") from error
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{layout.config} is not valid TOML: {error}") from error
    for key in document:
        if key not in ("store", "sync", "embedding", "search"):
            raise ConfigError(f"unknown configuration key {key!r} in {layout.config}")
    store = _table(document, "store", ("journal_mode",), layout.config)
    sync = _table(document, "sync", ("max_file_size",), layout.config)
    embedding = _table(document, "embedding", ("model",), layout.config)
    search = _table(document, "search", ("reranker",), layout.config)
    return _FileSettings(
        journal_mode=(
            _journal_mode(store["journal_mode"], f"journal_mode in {layout.config}")
            if "journal_mode" in store
            else None
        ),
        max_file_size=(
            _max_file_size(sync["max_file_size"], f"max_file_size in {layout.config}")
            if "max_file_size" in sync
            else None
        ),
        embedding_model=(
            _embedding_model(embedding["model"], f"model in {layout.config}")
            if "model" in embedding
            else None
        ),
        reranker=(
            _reranker(search["reranker"], f"reranker in {layout.config}")
            if "reranker" in search
            else None
        ),
    )


def _journal_mode(value: object, where: str) -> str:
    if value not in JOURNAL_MODES:
        choices = ", ".join(JOURNAL_MODES)
        raise ConfigError(f"{where} is {value!r}; use one of {choices}")
    return str(value)


def _max_file_size(value: object, where: str) -> int:
    """A whole number of bytes above 0, from the file (an integer) or the environment (digits)."""
    number = int(value) if isinstance(value, str) and value.isascii() and value.isdigit() else value
    if isinstance(number, bool) or not isinstance(number, int) or number <= 0:
        raise ConfigError(f"{where} is {value!r}; use a whole number of bytes above 0")
    return number


def _embedding_model(value: object, where: str) -> str:
    choices = (_aran.AUTO, _aran.NONE, *EMBEDDERS)
    if value not in choices:
        raise ConfigError(f"{where} is {value!r}; use one of {', '.join(choices)}")
    return str(value)


def _reranker(value: object, where: str) -> str:
    choices = (_aran.NONE, *RERANKERS)
    if value not in choices:
        raise ConfigError(f"{where} is {value!r}; use one of {', '.join(choices)}")
    return str(value)


def load_config(layout: Layout, environ: Mapping[str, str]) -> Config:
    """Read the configuration: the environment overrides the file, the file the defaults.

    The keys have no flag, as decided at the sign-offs of Phases 3, 4, 8 and 9; a flag would come
    first.
    """
    # Read the file first: a bad file is an error whatever the environment says.
    from_file = _read_file(layout)
    journal_mode = environ.get(JOURNAL_MODE_ENV)
    max_file_size = environ.get(MAX_FILE_SIZE_ENV)
    embedding_model = environ.get(EMBEDDING_MODEL_ENV)
    reranker = environ.get(RERANKER_ENV)
    return Config(
        journal_mode=(
            _journal_mode(journal_mode, JOURNAL_MODE_ENV)
            if journal_mode
            else from_file.journal_mode or DEFAULT_JOURNAL_MODE
        ),
        max_file_size=(
            _max_file_size(max_file_size, MAX_FILE_SIZE_ENV)
            if max_file_size
            else from_file.max_file_size or DEFAULT_MAX_FILE_SIZE
        ),
        embedding_model=(
            _embedding_model(embedding_model, EMBEDDING_MODEL_ENV)
            if embedding_model
            else from_file.embedding_model or _aran.AUTO
        ),
        reranker=(
            _reranker(reranker, RERANKER_ENV) if reranker else from_file.reranker or _aran.NONE
        ),
    )


@dataclass(frozen=True)
class CreateResult:
    """The tower ``init`` made; ``to_dict()`` is its ``--json`` document."""

    tower: Path

    def to_dict(self) -> dict[str, object]:
        return {"schema_version": JSON_SCHEMA_VERSION, "tower": str(self.tower)}


@dataclass(frozen=True)
class Status:
    """What ``status`` reports; ``to_dict()`` is its ``--json`` document.

    ``vectors`` counts the passages that have one and ``truncated_vectors`` those of them made of
    the start of a passage only. ``stale_vectors`` is all of them when another model or setting
    than the configured one made them, else 0.
    """

    tower: Path
    tower_schema_version: int
    size_bytes: int
    sources: int
    documents: int
    passages: int
    fingerprint: dict[str, object]
    stale_documents: int
    vectors: int
    truncated_vectors: int
    stale_vectors: int

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": JSON_SCHEMA_VERSION,
            "tower": str(self.tower),
            "tower_schema_version": self.tower_schema_version,
            "size_bytes": self.size_bytes,
            "sources": self.sources,
            "documents": self.documents,
            "passages": self.passages,
            "fingerprint": self.fingerprint,
            "stale_documents": self.stale_documents,
            "vectors": self.vectors,
            "truncated_vectors": self.truncated_vectors,
            "stale_vectors": self.stale_vectors,
        }


@dataclass(frozen=True)
class DoctorCheck:
    """One check of ``doctor``: ``ok``, ``warn``, ``fail``, or ``skip`` where it cannot be made."""

    name: str
    status: str
    detail: str


@dataclass(frozen=True)
class DoctorReport:
    """What ``doctor`` found; a ``fail`` is a problem, a ``warn`` is not."""

    checks: tuple[DoctorCheck, ...]
    sqlite_compile_options: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return all(check.status != "fail" for check in self.checks)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": JSON_SCHEMA_VERSION,
            "ok": self.ok,
            "checks": [
                {"name": check.name, "status": check.status, "detail": check.detail}
                for check in self.checks
            ],
            "sqlite_compile_options": list(self.sqlite_compile_options),
        }


@dataclass(frozen=True)
class ExportResult:
    """The copy ``export`` wrote."""

    path: Path
    size_bytes: int

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": JSON_SCHEMA_VERSION,
            "path": str(self.path),
            "size_bytes": self.size_bytes,
        }


@dataclass(frozen=True)
class MigrateResult:
    """What ``migrate`` did.

    ``backup`` is None when the schema was already current; ``journal_switch`` is the journal mode
    the tower was in and the one it was switched to, None when the mode did not change.
    """

    tower: Path
    from_version: int
    to_version: int
    backup: Path | None
    journal_switch: tuple[str, str] | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": JSON_SCHEMA_VERSION,
            "tower": str(self.tower),
            "from_version": self.from_version,
            "to_version": self.to_version,
            "backup": None if self.backup is None else str(self.backup),
            "journal_switch": (
                None
                if self.journal_switch is None
                else {"from": self.journal_switch[0], "to": self.journal_switch[1]}
            ),
        }


@dataclass(frozen=True)
class ReindexResult:
    """The search index ``reindex`` built again; ``to_dict()`` is its ``--json`` document.

    ``passages`` counts the passages the index holds now.
    """

    tower: Path
    passages: int

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": JSON_SCHEMA_VERSION,
            "tower": str(self.tower),
            "passages": self.passages,
        }


@dataclass(frozen=True)
class SourceInfo:
    """A source registered in a tower, with what it holds; ``to_dict()`` is its ``--json`` document.

    ``revision`` and ``revision_dirty`` are what the last sync read from a git source, None before
    one and for a directory.
    """

    name: str
    kind: str
    location: Path
    documents: int
    passages: int
    added_at: str
    synced_at: str | None
    revision: str | None
    revision_dirty: bool | None

    def _fields(self) -> dict[str, object]:
        return {
            "name": self.name,
            "kind": self.kind,
            "location": str(self.location),
            "documents": self.documents,
            "passages": self.passages,
            "added_at": self.added_at,
            "synced_at": self.synced_at,
            "revision": self.revision,
            "revision_dirty": self.revision_dirty,
        }

    def to_dict(self) -> dict[str, object]:
        return {"schema_version": JSON_SCHEMA_VERSION, **self._fields()}


@dataclass(frozen=True)
class SyncReport:
    """What ``sync`` did, source by source; ``to_dict()`` is its ``--json`` document.

    The totals add up the sources; ``skipped`` counts files and ``redacted`` the secrets replaced. A
    dry run reports what a sync would do. ``ok`` is False when a whole source could not be read.
    ``embedding`` says what was embedded, None when nothing embeds and in a dry run.
    """

    dry_run: bool
    sources: tuple[SourceSync, ...]
    embedding: EmbeddingReport | None = None

    @property
    def ok(self) -> bool:
        # A skip with an empty path is the source's folder itself.
        return all(file.path for source in self.sources for file in source.skipped)

    @property
    def added(self) -> int:
        return sum(source.added for source in self.sources)

    @property
    def changed(self) -> int:
        return sum(source.changed for source in self.sources)

    @property
    def renamed(self) -> int:
        return sum(source.renamed for source in self.sources)

    @property
    def removed(self) -> int:
        return sum(source.removed for source in self.sources)

    @property
    def unchanged(self) -> int:
        return sum(source.unchanged for source in self.sources)

    @property
    def skipped(self) -> int:
        return sum(len(source.skipped) for source in self.sources)

    @property
    def redacted(self) -> int:
        return sum(source.redacted for source in self.sources)

    @property
    def passages(self) -> int:
        return sum(source.passages for source in self.sources)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": JSON_SCHEMA_VERSION,
            "dry_run": self.dry_run,
            "sources": [source.to_dict() for source in self.sources],
            "totals": {
                "added": self.added,
                "changed": self.changed,
                "renamed": self.renamed,
                "removed": self.removed,
                "unchanged": self.unchanged,
                "skipped": self.skipped,
                "redacted": self.redacted,
                "passages": self.passages,
            },
            "embedding": None if self.embedding is None else self.embedding.to_dict(),
        }


@dataclass(frozen=True)
class PurgedDocument:
    """A document a purge removed, or would remove: its source and its path in the source."""

    source: str
    path: str


@dataclass(frozen=True)
class PurgeReport:
    """What ``purge`` removed, or with ``dry_run`` would remove; ``to_dict()`` is its ``--json``.

    ``sources`` names the sources touched: the one purged whole, else those that had a document
    removed. ``passages`` counts the passages of the documents.
    """

    dry_run: bool
    sources: tuple[str, ...]
    documents: tuple[PurgedDocument, ...]
    passages: int

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": JSON_SCHEMA_VERSION,
            "dry_run": self.dry_run,
            "sources": list(self.sources),
            "documents": [{"source": d.source, "path": d.path} for d in self.documents],
            "passages": self.passages,
        }


def sources_to_dict(sources: list[SourceInfo]) -> dict[str, object]:
    """The ``--json`` document of ``source list``: the sources, each without its own version."""
    return {"schema_version": JSON_SCHEMA_VERSION, "sources": [s._fields() for s in sources]}


def _values(chosen: str | Sequence[str] | None) -> tuple[str, ...]:
    """A filter's values: a single string is one value, never its characters."""
    if chosen is None:
        return ()
    return (chosen,) if isinstance(chosen, str) else tuple(chosen)


def _source_info(row: _moroes.SourceRow) -> SourceInfo:
    return SourceInfo(
        name=row.name,
        kind=row.kind,
        location=Path(row.location),
        documents=row.documents,
        passages=row.passages,
        added_at=row.added_at,
        synced_at=row.synced_at,
        revision=row.revision,
        revision_dirty=row.revision_dirty,
    )


def _source_root(path: PathLike) -> Path:
    """``path`` resolved, as a source's location: a directory that exists, with a UTF-8 path."""
    root = Path(path).resolve()
    if not root.exists():
        raise KarazhanError(f"{root} does not exist")
    if not root.is_dir():
        raise KarazhanError(f"{root} is not a directory")
    if not is_utf8(str(root)):
        shown = printable(str(root))
        raise KarazhanError(f"{shown} is not a valid UTF-8 path; rename it to add it as a source")
    return root


def _warn_overlaps(source: SourceInfo, rows: Iterable[_moroes.SourceRow]) -> None:
    """Warn of each other source that holds ``source``'s folder or lies inside it."""
    for other in map(_source_info, rows):
        # ``is_relative_to`` compares whole names: /a/docs is not inside /a/doc.
        if other.name != source.name and (
            source.location.is_relative_to(other.location)
            or other.location.is_relative_to(source.location)
        ):
            logger.warning(
                "the source %r overlaps the source %r (%s): a file that both read is found twice"
                " in a search",
                source.name,
                other.name,
                printable(str(other.location)),
            )


def _purge_report(dry_run: bool, plan: _moroes.PurgePlan) -> PurgeReport:
    return PurgeReport(
        dry_run=dry_run,
        sources=plan.sources,
        documents=tuple(PurgedDocument(source, path) for source, path in plan.documents),
        passages=plan.passages,
    )


def _orphans_check(connection: _moroes.Connection) -> DoctorCheck:
    orphans = _moroes.orphan_rows(connection)
    if orphans:
        return DoctorCheck("orphans", "fail", f"foreign_key_check: {orphans} rows with no parent")
    return DoctorCheck("orphans", "ok", "foreign_key_check: none")


def _index_check(problems: Sequence[str]) -> DoctorCheck:
    if problems:
        detail = "; ".join(problems)
        return DoctorCheck("index", "fail", f'{detail}; run "karazhan reindex"')
    return DoctorCheck("index", "ok", "every passage is in the search index")


def _journal_check(layout: Layout, config: Config, journal: str) -> DoctorCheck:
    wanted = _moroes.wanted_journal_mode(layout, config.journal_mode)
    if not _moroes.journal_mode_ok(config.journal_mode, wanted, journal):
        detail = f'{journal}, but the configuration asks for {wanted}; run "karazhan migrate"'
        return DoctorCheck("journal", "warn", f"{detail} to switch")
    if journal != wanted:  # auto, and SQLite may have refused write-ahead logging here
        detail = f'{journal} (write-ahead logging is not in use; journal_mode = "wal" turns it on)'
        return DoctorCheck("journal", "ok", detail)
    return DoctorCheck("journal", "ok", journal)


def _vectors_check(connection: _moroes.Connection, layout: Layout) -> DoctorCheck:
    """Whether every vector is as long as the fingerprint's dimensions of float32 make it."""
    with _moroes.snapshot(connection):  # a sync must not replace the vectors between the reads
        vectors = _moroes.vector_counts(connection)[0]
        if not vectors:
            return DoctorCheck("vectors", "skip", "the tower has no vectors")
        if _moroes.meta_problems(connection):
            return DoctorCheck("vectors", "skip", "not checked while the meta rows are damaged")
        recorded = _moroes.read_fingerprint(connection, layout).get("embedding")
        dimensions = recorded.get("dimensions") if isinstance(recorded, dict) else None
        if not isinstance(dimensions, int):
            problem = "the fingerprint does not say how long the vectors are"
        elif wrong := _moroes.misshapen_vectors(connection, 4 * dimensions):
            problem = f"{wrong} of {vectors} vectors do not have {dimensions} dimensions"
        else:
            return DoctorCheck("vectors", "ok", f"every vector has {dimensions} dimensions")
    return DoctorCheck("vectors", "fail", f'{problem}; run "karazhan sync --reembed"')


def _meta_check(connection: _moroes.Connection) -> DoctorCheck:
    problems = _moroes.meta_problems(connection)
    if problems:
        return DoctorCheck("meta", "fail", "; ".join(problems))
    return DoctorCheck("meta", "ok", "created_at, created_by, last_written_by and fingerprint")


def _permissions_check(layout: Layout) -> DoctorCheck:
    # A variable, not sys.platform itself: mypy would call the code below unreachable on Windows.
    platform = sys.platform
    if platform == "win32":
        return DoctorCheck("permissions", "skip", "not checked on Windows")
    modes = {
        path: stat.S_IMODE(path.stat().st_mode) for path in (layout.directory, layout.database)
    }
    loose = [f"{path} has mode {oct(mode)}" for path, mode in modes.items() if mode & 0o077]
    if loose:
        return DoctorCheck("permissions", "warn", "; ".join(loose))
    return DoctorCheck("permissions", "ok", "readable by its owner only")


def _location_check(layout: Layout, journal: str) -> DoctorCheck:
    platform = sys.platform
    if platform == "darwin":
        return DoctorCheck("location", "skip", "not checked on macOS")
    kind = _moroes.network_filesystem(layout.directory)
    if kind is None:
        return DoctorCheck("location", "ok", "no network file system detected")
    logging = "on, which a network file system does not support" if journal == "wal" else "off"
    detail = (
        f"{layout.directory} is a network file system ({kind}); write-ahead logging is {logging}"
    )
    return DoctorCheck("location", "warn", detail)


class Tower:
    """A tower: one SQLite file with the library it holds. Open or create one, and close it.

    A tower of an older schema opens, so that ``migrate`` can bring it up; every other method then
    raises ``TowerNeedsMigrationError``. A tower opened read-only cannot be written: every method
    that writes raises ``KarazhanError``. After ``close`` every method raises ``KarazhanError``. Use
    it as a context manager to close it.
    """

    def __init__(self, layout: Layout, config: Config, connection: _moroes.Connection) -> None:
        self._layout = layout
        self._config = config
        self._connection: _moroes.Connection | None = connection
        self._vectors: _aran.VectorSearch | None = None
        self._reranker: Reranker | None = None

    @classmethod
    def create(cls, path: PathLike | None = None) -> Self:
        """Create a tower in ``path`` (default: ``KARAZHAN_TOWER``, then the current directory)."""
        layout = create_layout(None if path is None else Path(path), os.environ)
        config = load_config(layout, os.environ)
        with _moroes.guard(layout, "create"):
            _moroes.create_tower(layout, config.journal_mode)
            return cls(layout, config, _moroes.open_tower(layout))

    @classmethod
    def open(cls, path: PathLike | None = None, *, read_only: bool = False) -> Self:
        """Open the tower of ``path``, of ``KARAZHAN_TOWER``, or the nearest one above here.

        With ``read_only`` SQLite opens the file for reading only, and ``sync``, ``add_source``,
        ``move_source``, ``remove_source``, ``purge``, ``reindex`` and a ``migrate`` that has
        something to do raise ``KarazhanError`` before they write or lock anything; a dry run
        works. ``export`` raises it too: SQLite refuses the copy on such a connection. Each call
        sees what other processes have written by then. A tower left by a writer that was stopped
        in a rollback journal cannot be read until a command that may write has recovered it.
        """
        layout = find_layout(None if path is None else Path(path), os.environ)
        config = load_config(layout, os.environ)
        with _moroes.guard(layout, "open"):
            return cls(layout, config, _moroes.open_tower(layout, read_only=read_only))

    @property
    def path(self) -> Path:
        """The tower's database file."""
        return self._layout.database

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
            self._vectors = None  # the model and the vectors held in memory
            self._reranker = None

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    @contextmanager
    def _working(self, operation: str, *, migrating: bool = False) -> Iterator[_moroes.Connection]:
        """The open connection, for a method that needs the tower at its current schema."""
        if self._connection is None:
            raise KarazhanError(f"the tower {self._layout.database} is closed")
        with _moroes.guard(self._layout, operation):
            if not migrating:
                _moroes.require_current(self._connection, self._layout)
            yield self._connection

    def _vector_search(self) -> _aran.VectorSearch:
        """The vector search of this tower, made when first asked for and then kept."""
        if self._vectors is None:
            self._vectors = _aran.VectorSearch(self._layout, self._config.embedding_model)
        return self._vectors

    def _configured_reranker(self) -> Reranker | None:
        """The configured reranker, made when first asked for and then kept; None for none."""
        if self._reranker is None and self._config.reranker != _aran.NONE:
            self._reranker = RERANKERS[self._config.reranker]()
        return self._reranker

    def status(self) -> Status:
        with self._working("read") as connection:
            sources, documents, passages = _moroes.counts(connection)
            vectors, truncated = _moroes.vector_counts(connection)
            fingerprint = _moroes.read_fingerprint(connection, self._layout)
            database = self._layout.database
            log = database.with_name(database.name + "-wal")
            size = database.stat().st_size + (log.stat().st_size if log.exists() else 0)
            return Status(
                tower=database,
                tower_schema_version=_moroes.schema_version(connection),
                size_bytes=size,
                sources=sources,
                documents=documents,
                passages=passages,
                fingerprint=fingerprint,
                stale_documents=_curator.stale_documents(connection),
                vectors=vectors,
                truncated_vectors=truncated,
                stale_vectors=_aran.stale_vectors(
                    fingerprint, vectors, self._config.embedding_model
                ),
            )

    def _stale_documents(self) -> int:
        """``status``'s ``stale_documents`` alone, which the MCP server asks for at each search."""
        with self._working("read") as connection:
            return _curator.stale_documents(connection)

    def doctor(self) -> DoctorReport:
        """Check the tower, in the order of the report.

        An unsupported SQLite, a foreign file and a newer schema stop every command when the tower
        opens, so the first two checks are reached only when they pass.
        """
        with self._working("check") as connection:
            version, current = _moroes.sqlite_version(), _moroes.current_version()
            minimum = _moroes.MINIMUM_SQLITE_TEXT
            # The index is read before the integrity check, and a complaint about the index alone
            # is asked about twice: a connection that read the index before another one synced
            # may still hold it as it was, which is not damage.
            index = _moroes.index_problems(connection)
            problems = _moroes.integrity_problems(connection)
            if problems and _moroes.only_index_problems(problems):
                problems = _moroes.integrity_problems(connection)
                if problems and not index:  # what only the check sees
                    index = [_moroes.INDEX_DAMAGED]
            journal = _moroes.current_journal_mode(connection)
            checks = (
                DoctorCheck("sqlite", "ok", f"{version} with FTS5 (minimum {minimum})"),
                DoctorCheck(
                    "schema", "ok", f"version {current} of {current}, application id matches"
                ),
                DoctorCheck(
                    "integrity",
                    "fail" if problems else "ok",
                    "integrity_check: " + ("; ".join(problems[:3]) if problems else "ok"),
                ),
                # A damaged file may not survive the scans below; the integrity check says it all.
                _orphans_check(connection)
                if not problems
                else DoctorCheck("orphans", "skip", "not checked after a failed integrity check"),
                # A problem of the index alone still gets this check, which names the remedy.
                _index_check(index)
                if _moroes.only_index_problems(problems)
                else DoctorCheck("index", "skip", "not checked after a failed integrity check"),
                _vectors_check(connection, self._layout)
                if not problems
                else DoctorCheck("vectors", "skip", "not checked after a failed integrity check"),
                _meta_check(connection)
                if not problems
                else DoctorCheck("meta", "skip", "not checked after a failed integrity check"),
                _journal_check(self._layout, self._config, journal),
                _permissions_check(self._layout),
                _location_check(self._layout, journal),
            )
            return DoctorReport(checks, tuple(_moroes.compile_options(connection)))

    def export(self, destination: PathLike) -> ExportResult:
        """Write one compacted, self-contained copy of the tower; it never overwrites a file.

        A read: it takes no lock and writes nothing to the tower, and ``VACUUM INTO`` copies one
        consistent snapshot while others read or write.
        """
        target = Path(destination)
        with self._working("export") as connection:
            # Before the destination is made: VACUUM INTO is a write to ``query_only``.
            _moroes.require_writable(connection, self._layout)
            _moroes.export_to(connection, target)
            return ExportResult(target, target.stat().st_size)

    def migrate(self) -> MigrateResult:
        """Bring the tower up to this Karazhan: its schema, after a backup, and its journal mode.

        The journal mode is the configured one, applied even when the schema is current: this is
        the command that makes a tower match its configuration. A tower that already matches is
        left be, with no lock taken and nothing written.
        """
        database = self._layout.database
        with self._working("migrate", migrating=True) as connection:
            version = _moroes.schema_version(connection)
            _moroes.refuse_newer(version, self._layout)
            before = _moroes.current_journal_mode(connection)
            wanted = _moroes.wanted_journal_mode(self._layout, self._config.journal_mode)
            settled = _moroes.journal_mode_ok(self._config.journal_mode, wanted, before)
            if version == _moroes.current_version() and settled:
                return MigrateResult(database, version, version, None)
            with _moroes.write_session(self._layout, connection, self._config.journal_mode):
                moved = _moroes.migrate_tower(connection, self._layout)
            after = _moroes.current_journal_mode(connection)
            switch = (before, after) if after != before else None
            return MigrateResult(
                database, moved.from_version, moved.to_version, moved.backup, switch
            )

    def reindex(self) -> ReindexResult:
        """Build the search index again from the passages stored, the remedy ``doctor`` names.

        No source is read and no passage changes. It holds the write lock and is one transaction,
        so a failure changes no table. When the index cannot be rebuilt in this file, a
        ``KarazhanError`` says to create a new tower.
        """
        with (
            self._working("reindex") as connection,
            _moroes.write_session(self._layout, connection, self._config.journal_mode),
        ):
            passages = _moroes.rebuild_index(connection, self._layout)
            return ReindexResult(self._layout.database, passages)

    def sources(self) -> list[SourceInfo]:
        """The registered sources, by name, with the documents and passages each holds."""
        with self._working("read") as connection:
            return [_source_info(row) for row in _moroes.list_sources(connection)]

    def add_source(
        self, path: PathLike, *, name: str | None = None, kind: str = _sources.AUTO
    ) -> SourceInfo:
        """Register the directory ``path`` as a source; nothing is read from it until a sync.

        ``name`` defaults to the folder's name. ``kind`` is ``"auto"``, which picks the first
        registered kind that fits the folder (a git work tree is a ``"git"`` source), or a kind.
        A name or a location already registered is an error. A folder that holds another source's,
        or lies inside one, is registered and logged as a warning.
        """
        with self._working("write") as connection:
            root = _source_root(path)
            name = root.name if name is None else name
            if not name:
                raise KarazhanError("a source needs a name; give one with --name")
            if not is_utf8(name):
                raise KarazhanError(
                    "the source name is not valid UTF-8; choose another with --name"
                )
            if kind == _sources.AUTO:
                kind = _sources.detect_kind(root)
            elif kind not in _sources.SOURCES:
                known = ", ".join([_sources.AUTO, *sorted(_sources.SOURCES)])
                raise KarazhanError(f"unknown source kind {kind!r}; use one of {known}")
            elif not _sources.SOURCES[kind].detect(root):
                needs = _sources.SOURCES[kind].needs
                raise KarazhanError(f"{root} is not {needs}; use --kind auto to pick one that fits")
            with _moroes.write_session(self._layout, connection, self._config.journal_mode):
                added = _source_info(_moroes.add_source(connection, name, kind, root))
                _warn_overlaps(added, _moroes.list_sources(connection))
                return added

    def move_source(self, name: str, path: PathLike) -> SourceInfo:
        """Store ``path`` as the location of the source ``name``; nothing is read until a sync.

        For a folder that was moved: the source keeps its name, kind, documents and passages, and
        the next sync compares the content of every file with what is stored. ``path`` must be a
        directory that fits the source's kind and that no source is registered at. A folder that
        overlaps another source's is logged as a warning. Raises ``SourceNotFoundError`` for a
        name that is not registered.
        """
        with self._working("write") as connection:
            root = _source_root(path)
            with _moroes.write_session(self._layout, connection, self._config.journal_mode):
                kind = _moroes.source_named(connection, name).kind
                if not _sources.SOURCES[kind].detect(root):
                    needs = _sources.SOURCES[kind].needs
                    raise KarazhanError(
                        f"{root} is not {needs}, which the {kind} source {name!r} needs"
                    )
                moved = _source_info(_moroes.move_source(connection, name, root))
                _warn_overlaps(moved, _moroes.list_sources(connection))
                return moved

    def remove_source(self, name: str) -> SourceInfo:
        """Remove the source and the documents and passages it holds; files on disk are not touched.

        Raises ``SourceNotFoundError`` for a name that is not registered. The result says what the
        source held.
        """
        with (
            self._working("write") as connection,
            _moroes.write_session(self._layout, connection, self._config.journal_mode),
        ):
            return _source_info(_moroes.remove_source(connection, name))

    def purge(
        self,
        *,
        source: str | None = None,
        path: str | None = None,
        text: str | None = None,
        dry_run: bool = False,
    ) -> PurgeReport:
        """Remove what a selection finds from the tower, and clear it from the file itself.

        ``source`` alone removes that source with everything it holds. ``path`` is a glob
        (``fnmatch``, case-sensitive) on the document's path relative to its source, with ``/``
        between folders; ``text`` is a literal, case-sensitive string, and every whole document
        whose title holds it, or with a passage or a heading that holds it, goes. File paths are
        not matched (``path`` does that), but a document that names no title has its file name as
        its title, so that matches too. Either may be narrowed to one ``source``; ``path``
        and ``text`` do not combine, and one of the three is required (``ValueError`` otherwise).
        An unknown source raises ``SourceNotFoundError`` before anything is written. With
        ``dry_run`` the report says what would go and the tower is not written to. It never asks,
        and it applies the selection as it stands when it runs: a dry run shows the current
        selection, but a later call selects again, so documents added or changed in between are
        included or left out. The files in the source stay, so a path or text purge does not
        stick: the next sync indexes them again unless they are ignored.
        """
        return self._purge(source, path, text, dry_run=dry_run, confirmed=None)

    def _backup_count(self) -> int:
        """How many backups, written by a migration, the tower's backups folder holds."""
        try:
            return sum(1 for entry in self._layout.backups.iterdir() if entry.suffix == ".db")
        except OSError:
            # No folder, or none to read: a note on a purge that is done is not worth a failure.
            return 0

    def _purge(
        self,
        source: str | None,
        path: str | None,
        text: str | None,
        *,
        dry_run: bool,
        confirmed: PurgeReport | None,
    ) -> PurgeReport:
        """``purge``, and for the command line that asks first: with the dry run it showed as
        ``confirmed``, it removes nothing unless the selection, made again under the write lock,
        is the same one, so the answer is for what goes and not for what was once there.
        """
        if source is None and path is None and text is None:
            raise ValueError("purge needs a source, a path or a text")
        if path is not None and text is not None:
            raise ValueError("purge takes a path or a text, not both")
        if path == "" or text == "":
            raise ValueError("purge needs a path or a text that is not empty")
        if text is not None and not is_utf8(text):
            raise KarazhanError("the text to purge is not valid UTF-8")
        with self._working("purge" if not dry_run else "read") as connection:
            if dry_run:
                return _purge_report(True, _moroes.purge_plan(connection, source, path, text))
            expected = (
                None
                if confirmed is None
                else _moroes.PurgePlan(
                    confirmed.sources,
                    tuple((d.source, d.path) for d in confirmed.documents),
                    confirmed.passages,
                )
            )
            with _moroes.write_session(self._layout, connection, self._config.journal_mode):
                plan = _moroes.purge(connection, source, path, text, expected)
            return _purge_report(False, plan)

    def search(
        self,
        query: str,
        *,
        limit: int = 10,
        sources: str | Sequence[str] | None = None,
        paths: str | Sequence[str] | None = None,
        types: str | Sequence[str] | None = None,
        mode: str = _medivh.AUTO,
        budget: int = _medivh.BUDGET,
    ) -> SearchResults:
        """The passages that best answer ``query``, best first, as at most ``limit`` (at least 1)
        results.

        A result can be several neighbouring passages of one document, three at most. A passage
        with nine tenths of the three-word sequences of a better one (Jaccard) is left out and
        cited in that one's result's ``duplicates``. A document gets at most three results unless
        the other passages do not fill the list; those past the three come last. A near duplicate
        of a passage kept back that way takes its place when it can.

        ``mode`` is ``"auto"``, ``"hybrid"``, ``"lexical"`` (search by the words) or ``"vector"``
        (search by meaning); any other is a ``ValueError``. ``"hybrid"`` runs both searches and
        fuses their rankings. ``"auto"`` is hybrid when the tower's vectors can be used, else
        lexical: silently when the configured model is ``none`` or the tower has no vector, and
        with a warning that says why when there are vectors that cannot be used. The result's
        ``mode`` says which one ran.

        The texts of the results are ``budget`` words (whitespace-separated) at most in all, taken
        best first: a result that does not fit in what is left is left out whole, never cut, and a
        later smaller one may still fit. The best result stays even when it alone is over the
        budget. The citations of those left out are the ``omitted`` of what is returned.

        Each search takes its best ``max(20, 2 * limit)`` passages to make the results from. In a
        lexical search, passages that hold every word come first; when there are fewer than that
        and the query has two words or more, passages that hold some of them fill the rest. That
        second step leaves out English stop words (``the``, ``how``), unless the query
        holds nothing else, and then a word found in more than half of all the passages, unless
        every word left is. Text between a pair of ``"`` is a phrase, and a word that ends in
        ``*`` is a prefix; neither a phrase of several words nor a prefix is a stop word. Nothing
        else in the query is syntax.

        A vector search embeds the query with the configured model and ranks every passage that
        has a vector by exact cosine. A hybrid search takes that many of each of the two and
        scores a passage by the sum of 1 / (60 + rank) over its ranks.

        With a reranker configured (``[search] reranker``, ``KARAZHAN_RERANKER``), it scores the
        best 50 of those passages at most and they are ordered by its scores before anything else
        happens to them; the ones past the 50th follow in their order with the lowest of those
        scores. The result's ``reranker`` names it. One that fails is a ``KarazhanError``.

        ``"hybrid"`` and ``"vector"`` are a ``KarazhanError`` when nothing can embed the query
        (``auto`` as a model with none pulled included), when the tower has no vectors and when
        another model or setting made them. Passages without a vector cannot be found by meaning,
        and are warned of. The tower keeps the model and the vectors in memory until it is closed,
        and loads the vectors again after a change.

        Each filter is a string or a sequence of them: ``sources`` are source names, ``paths`` are
        globs (``fnmatch``, case-sensitive) on the document's path in its source, ``types`` are
        parser names such as ``markdown``. A passage must match one value of each filter given; the
        limit applies after the filters. An unknown source raises ``SourceNotFoundError`` and an
        unknown type ``KarazhanError``; a ``limit`` or ``budget`` below 1 or above
        9223372036854775807 (2**63 - 1) raises ``ValueError``, and one that is not an ``int`` (a
        ``bool`` included) ``TypeError``. A blank query finds nothing. A ``SearchResult``'s score
        compares only within one query. Nothing is written.
        """
        _medivh.require_count("limit", limit)
        _medivh.require_count("budget", budget)
        _medivh.require_mode(mode)
        with self._working("read") as connection:
            return _medivh.search(
                connection,
                self._vector_search(),
                query,
                limit,
                sources=_values(sources),
                paths=_values(paths),
                types=_values(types),
                mode=mode,
                budget=budget,
                reranker=self._configured_reranker(),
            )

    def read(
        self, citation: str, *, from_passage: int = 1, budget: int = _medivh.BUDGET
    ) -> DocumentText:
        """The stored text of the document ``citation`` names, under its headings.

        ``citation`` is what a search result shows: ``SOURCE/PATH``, and then ``:LINE`` or
        ``:START-END`` to read only the passages that touch those lines. A string that is itself a
        document's ``SOURCE/PATH`` is that document, whatever it ends in. It is looked up in the
        tower and never opened as a file: the text is what the last sync stored.

        The passages are read in order from the ``from_passage``-th of the document (counted from
        1), whole ones while their words (whitespace-separated) are ``budget`` at most in all, the
        first whatever its size. The result's ``next_passage`` is where to go on, None at the end.

        A ``KarazhanError`` names what is wrong: no such document, a string that names one in two
        sources, lines that hold no passage or do not make a range, or no passage from
        ``from_passage`` on. A ``from_passage`` or ``budget`` below 1 or above
        9223372036854775807 (2**63 - 1) raises ``ValueError``, and one that is not an ``int``
        ``TypeError``. Nothing is written.
        """
        _medivh.require_count("budget", budget)
        selected = self._selection(citation, from_passage)
        return selected.first(selected.within(budget))

    def _selection(self, citation: str, from_passage: int) -> _medivh.Selection:
        """What ``read`` pages, from one snapshot; the MCP server pages it by size."""
        _medivh.require_count("from_passage", from_passage)
        with self._working("read") as connection:
            return _medivh.select(connection, citation, from_passage)

    def _interrupt(self) -> None:
        """Stop the statement that the tower's thread runs; for the MCP server's other threads."""
        connection = self._connection
        if connection is not None:
            _moroes.interrupt(connection)

    def _recover(self) -> None:
        """After an interrupted call, on the tower's thread."""
        if self._connection is not None:
            _moroes.recover(self._connection)

    def evaluate(self, golden: PathLike, *, mode: str = _medivh.AUTO) -> EvalReport:
        """Score this tower's search against the questions of the golden file ``golden``.

        ``mode`` is the way of searching, as for ``search``, with the errors of that search.
        ``auto`` is settled once for all the questions, and the report says which mode ran. The
        configured reranker reorders as it does in ``search``, and the report names it.

        The file is JSON Lines (see ``README.md``); its name and checksum go into the report. An
        answer that names a document the tower does not have is a ``KarazhanError``, as a mistyped
        path must not read as a bad score. It reads the tower as of one moment, so a sync that
        runs meanwhile does not show in the report, and writes nothing. In a rollback journal
        (``journal_mode = "delete"``) it holds off writers until it ends, so a sync meanwhile can
        fail as busy.
        """
        _medivh.require_mode(mode)
        path = Path(golden)
        loaded = _chess.load_golden(path)
        return self._evaluate(
            loaded.questions,
            name=path.name,
            version=None,
            digest=loaded.digest,
            absent=_NOT_IN_TOWER,
            mode=mode,
        )

    def _evaluate(
        self,
        questions: Sequence[_chess.Question],
        *,
        name: str,
        version: str | None,
        digest: str,
        absent: str,
        mode: str,
    ) -> EvalReport:
        """Score the questions of a set of that name, version and digest against this tower.

        ``absent`` is for an answer whose document is missing (``_chess.require_documents``).
        """
        # One snapshot: the documents checked and the fingerprint are those the questions see.
        with self._working("evaluate") as connection, _moroes.snapshot(connection):
            _chess.require_documents(questions, _moroes.document_paths(connection), absent)
            retriever = _medivh.Retriever(
                connection, self._vector_search(), mode, self._configured_reranker()
            )
            return EvalReport(
                mode=retriever.mode,
                reranker=retriever.reranker,
                set_name=name,
                set_version=version,
                set_digest=digest,
                fingerprint=_moroes.read_fingerprint(connection, self._layout),
                questions=_chess.score(retriever, questions),
            )

    def sync(
        self,
        names: Sequence[str] | None = None,
        *,
        dry_run: bool = False,
        reembed: bool = False,
    ) -> SyncReport:
        """Bring the index up to date with the sources: all of them, or the ones ``names`` give.

        Each document is written in a transaction of its own, so an interrupted sync leaves a
        consistent tower and the next one resumes. A file that cannot be indexed is skipped and
        reported, never fatal; a source whose folder cannot be read is skipped whole, the others
        are synced, and the report's ``ok`` is False. An unknown name raises ``SourceNotFoundError``
        before anything is written. With ``dry_run`` the report says what would happen and the
        tower is not written to: no lock is taken.

        Then every passage that has no vector is embedded, of all sources whatever ``names`` say,
        by the configured model (``[embedding] model``, ``KARAZHAN_EMBEDDING_MODEL``); with
        ``auto`` and no model pulled, or with ``none``, nothing is and vectors there are stay.
        Vectors that another model or setting made are left, with a warning; ``reembed`` deletes
        every vector, once the model has embedded a first text, and embeds all passages again. A
        named model that cannot run here, or
        ``reembed`` with nothing to embed with, is a ``KarazhanError`` before anything is written;
        a failure while embedding keeps what was written until then, and the next sync resumes.
        ``reembed`` with ``dry_run`` is a ``ValueError``.
        """
        if reembed and dry_run:
            raise ValueError("sync takes reembed or dry_run, not both")
        limit = self._config.max_file_size
        embedding = None
        with self._working("sync") as connection:
            if dry_run:
                found = _curator.sync(
                    connection, self._layout, names, dry_run=True, max_file_size=limit
                )
            else:
                # Before anything is written, so that a wrong setup costs nothing.
                embedder = _aran.embedder_for(self._config.embedding_model, required=reembed)
                with _moroes.write_session(self._layout, connection, self._config.journal_mode):
                    found = _curator.sync(
                        connection, self._layout, names, dry_run=False, max_file_size=limit
                    )
                    if embedder is not None:
                        embedding = _aran.embed(
                            connection,
                            self._layout,
                            embedder,
                            _curator.progress,
                            reembed=reembed,
                        )
            return SyncReport(dry_run, tuple(found), embedding)
