"""Karazhan: a local-first knowledge library that returns ranked, cited passages."""

from importlib.metadata import version as _distribution_version

from karazhan._aran import EmbeddingReport
from karazhan._benchmarks import evaluate_set, pull_benchmark
from karazhan._chess import (
    Difference,
    EvalComparison,
    EvalReport,
    QuestionScore,
    Scores,
    compare,
)
from karazhan._curator import Redaction, SourceSync
from karazhan._embedders import pull_model
from karazhan._errors import (
    KarazhanError,
    SourceNotFoundError,
    TowerBusyError,
    TowerNeedsMigrationError,
    TowerNotFoundError,
)
from karazhan._medivh import DocumentSection, DocumentText, SearchResult, SearchResults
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
]
