"""Karazhan: a local-first knowledge library that returns ranked, cited passages."""

from importlib.metadata import version as _distribution_version

from karazhan._errors import (
    KarazhanError,
    TowerBusyError,
    TowerNeedsMigrationError,
    TowerNotFoundError,
)
from karazhan._tower import (
    CreateResult,
    DoctorCheck,
    DoctorReport,
    ExportResult,
    MigrateResult,
    Status,
    Tower,
)

__version__: str = _distribution_version("karazhan")

__all__ = [
    "CreateResult",
    "DoctorCheck",
    "DoctorReport",
    "ExportResult",
    "KarazhanError",
    "MigrateResult",
    "Status",
    "Tower",
    "TowerBusyError",
    "TowerNeedsMigrationError",
    "TowerNotFoundError",
    "__version__",
]
