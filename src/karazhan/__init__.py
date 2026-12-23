"""Karazhan: a local-first knowledge library that returns ranked, cited passages."""

from importlib.metadata import version as _distribution_version

from karazhan._attumen import SearchResult
from karazhan._curator import Redaction, SourceSync
from karazhan._errors import (
    KarazhanError,
    SourceNotFoundError,
    TowerBusyError,
    TowerNeedsMigrationError,
    TowerNotFoundError,
)
from karazhan._sources import SkippedFile
from karazhan._tower import (
    DoctorCheck,
    DoctorReport,
    ExportResult,
    MigrateResult,
    PurgedDocument,
    PurgeReport,
    ReindexResult,
    SourceInfo,
    Status,
    SyncReport,
    Tower,
)

__version__: str = _distribution_version("karazhan")

__all__ = [
    "DoctorCheck",
    "DoctorReport",
    "ExportResult",
    "KarazhanError",
    "MigrateResult",
    "PurgeReport",
    "PurgedDocument",
    "Redaction",
    "ReindexResult",
    "SearchResult",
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
]
