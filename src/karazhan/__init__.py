"""Karazhan: a local-first knowledge library that returns ranked, cited passages."""

from importlib.metadata import version as _distribution_version

from karazhan._errors import (
    KarazhanError,
    SourceNotFoundError,
    TowerBusyError,
    TowerNeedsMigrationError,
    TowerNotFoundError,
)
from karazhan._tower import (
    DoctorCheck,
    DoctorReport,
    ExportResult,
    MigrateResult,
    SourceInfo,
    Status,
    Tower,
)

__version__: str = _distribution_version("karazhan")

__all__ = [
    "DoctorCheck",
    "DoctorReport",
    "ExportResult",
    "KarazhanError",
    "MigrateResult",
    "SourceInfo",
    "SourceNotFoundError",
    "Status",
    "Tower",
    "TowerBusyError",
    "TowerNeedsMigrationError",
    "TowerNotFoundError",
    "__version__",
]
