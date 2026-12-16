"""The Opera: the ``karazhan`` command line.

A command parses its arguments, calls the engine and renders the result; it holds no other logic.
"""

import json
import logging
from pathlib import Path
from typing import Any, NoReturn

import click

from karazhan import (
    DoctorReport,
    ExportResult,
    KarazhanError,
    MigrateResult,
    Status,
    Tower,
    TowerNeedsMigrationError,
    __version__,
)
from karazhan._tower import CreateResult

EXIT_FAILURE = 1
EXIT_NEEDS_MIGRATION = 3


class _Command(click.Command):
    """A command with the options every command takes and the one mapping of errors to exits."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.params += [
            click.Option(
                ["--tower", "tower_path"],
                type=click.Path(file_okay=False, readable=False, path_type=Path),
                metavar="DIR",
                help="The directory that holds .karazhan/. Default: KARAZHAN_TOWER, else the"
                " nearest tower above here; for init, KARAZHAN_TOWER, else here.",
            ),
            click.Option(["--json", "as_json"], is_flag=True, help="Print one JSON document."),
        ]

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except TowerNeedsMigrationError as error:
            _fail(ctx, error, EXIT_NEEDS_MIGRATION)
        except KarazhanError as error:
            _fail(ctx, error, EXIT_FAILURE)


def _fail(ctx: click.Context, error: KarazhanError, code: int) -> NoReturn:
    click.echo(f"karazhan: {error}", err=True)
    ctx.exit(code)


def _show(document: dict[str, object], as_json: bool, text: str) -> None:
    """Print the result: the JSON document, or the human text."""
    click.echo(json.dumps(document, indent=2) if as_json else text)


def _size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024**2:
        return f"{size_bytes / 1024:.0f} KiB"
    return f"{size_bytes / 1024**2:.1f} MiB"


def _rows(rows: list[tuple[str, str]]) -> str:
    return "\n".join(f"{label:<12}{value}" for label, value in rows)


def _status_text(status: Status) -> str:
    built = ", ".join(
        f"{part} {json.dumps(value) if value else '-'}"
        for part, value in status.fingerprint.items()
    )
    return _rows(
        [
            ("tower", str(status.tower)),
            ("schema", f"{status.tower_schema_version} (current)"),
            ("size", _size(status.size_bytes)),
            ("sources", str(status.sources)),
            ("documents", str(status.documents)),
            ("passages", str(status.passages)),
            ("built with", built),
            ("stale", str(status.stale_documents) if status.stale_documents else "nothing"),
        ]
    )


def _doctor_text(report: DoctorReport, verbose: bool) -> str:
    lines = [f"{c.status:<4}  {c.name:<12}  {c.detail}" for c in report.checks]
    if verbose:
        lines += ["", "SQLite compile options:", *(f"  {o}" for o in report.sqlite_compile_options)]
    return "\n".join(lines)


class _Diagnostics(logging.Handler):
    """What the engine logs, as a line on standard error."""

    def emit(self, record: logging.LogRecord) -> None:
        click.echo(f"karazhan: {record.getMessage()}", err=True)


@click.group()
@click.version_option(__version__, prog_name="karazhan", message="%(prog)s %(version)s")
@click.pass_context
def main(ctx: click.Context) -> None:
    """Karazhan: a local-first knowledge library."""
    engine, handler = logging.getLogger("karazhan"), _Diagnostics()
    engine.addHandler(handler)
    ctx.call_on_close(lambda: engine.removeHandler(handler))


@main.command(cls=_Command)
def init(tower_path: Path | None, as_json: bool) -> None:
    """Create a tower in --tower, in KARAZHAN_TOWER, or else in the current directory."""
    with Tower.create(tower_path) as tower:
        _show(CreateResult(tower.path).to_dict(), as_json, f"created tower {tower.path}")


@main.command(cls=_Command)
def status(tower_path: Path | None, as_json: bool) -> None:
    """Show what the tower holds: counts, size, how it was built and what is stale."""
    with Tower.open(tower_path) as tower:
        result = tower.status()
    _show(result.to_dict(), as_json, _status_text(result))


@main.command(cls=_Command)
@click.option("--verbose", is_flag=True, help="Also list SQLite's compile options.")
def doctor(tower_path: Path | None, as_json: bool, verbose: bool) -> None:
    """Check the tower and its surroundings; exits 1 if a check fails."""
    with Tower.open(tower_path) as tower:
        report = tower.doctor()
    _show(report.to_dict(), as_json, _doctor_text(report, verbose))
    if not report.ok:
        raise click.exceptions.Exit(EXIT_FAILURE)


@main.command(cls=_Command)
@click.argument("destination", type=click.Path(dir_okay=False, path_type=Path))
def export(tower_path: Path | None, as_json: bool, destination: Path) -> None:
    """Copy the tower into one compacted, self-contained file; never overwrites DESTINATION."""
    with Tower.open(tower_path) as tower:
        result: ExportResult = tower.export(destination)
    _show(result.to_dict(), as_json, str(result.path))
    if not as_json:
        click.echo(f"karazhan: exported {_size(result.size_bytes)}, compacted", err=True)


@main.command(cls=_Command)
def migrate(tower_path: Path | None, as_json: bool) -> None:
    """Bring a tower up to this version: its schema, after a backup, and its journal mode."""
    with Tower.open(tower_path) as tower:
        result: MigrateResult = tower.migrate()
    if result.backup is None:
        text = f"tower is already at schema {result.to_version}"
    else:
        text = (
            f"migrated tower {result.tower} from schema {result.from_version}"
            f" to {result.to_version}"
        )
    _show(result.to_dict(), as_json, text)
    if not as_json:
        if result.backup is not None:
            click.echo(f"karazhan: backup at {result.backup}", err=True)
        if result.journal_switch is not None:
            before, after = result.journal_switch
            click.echo(f"karazhan: journal mode switched from {before} to {after}", err=True)
