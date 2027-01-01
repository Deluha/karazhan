"""The Opera: the ``karazhan`` command line.

A command parses its arguments, calls the engine and renders the result; it holds no other logic.
"""

import hashlib
import io
import json
import logging
import sys
import textwrap
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, NoReturn

import click

from karazhan import (
    Difference,
    DoctorReport,
    DocumentText,
    EvalComparison,
    EvalReport,
    ExportResult,
    KarazhanError,
    MigrateResult,
    PurgeReport,
    ReindexResult,
    SearchResult,
    SourceInfo,
    SourceSync,
    Status,
    SyncReport,
    Tower,
    TowerNeedsMigrationError,
    __version__,
    compare,
    evaluate_set,
    pull_benchmark,
    pull_model,
)
from karazhan._benchmarks import BENCHMARKS, benchmark_directory, is_pulled, pulled_to_dict
from karazhan._chess import METRICS, OVERALL, load_report
from karazhan._curator import progress
from karazhan._embedders import EMBEDDERS, is_model_pulled, model_to_dict, pinned_model
from karazhan._errors import printable, size_text
from karazhan._medivh import BUDGET, MAX_LIMIT, SEARCH_MODES
from karazhan._parsers import PARSERS
from karazhan._sources import AUTO, SOURCES, SYMLINK_OUTSIDE
from karazhan._tower import BACKUPS_NAME, DIRECTORY_NAME, CreateResult, sources_to_dict

EXIT_FAILURE = 1
EXIT_NEEDS_MIGRATION = 3
SHOWN_DUPLICATES = 3  # the citations a search result names of those like it


class _Command(click.Command):
    """A command with the options commands take and the one mapping of errors to exits."""

    takes_tower = True
    takes_json = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.takes_tower:
            self.params.append(
                click.Option(
                    ["--tower", "tower_path"],
                    type=click.Path(file_okay=False, readable=False, path_type=Path),
                    metavar="DIR",
                    help="The directory that holds .karazhan/. Default: KARAZHAN_TOWER, else the"
                    " nearest tower above here; for init, KARAZHAN_TOWER, else here.",
                )
            )
        if self.takes_json:
            self.params.append(
                click.Option(["--json", "as_json"], is_flag=True, help="Print one JSON document.")
            )

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except TowerNeedsMigrationError as error:
            _fail(ctx, error, EXIT_NEEDS_MIGRATION)
        except KarazhanError as error:
            _fail(ctx, error, EXIT_FAILURE)


class _TowerlessCommand(_Command):
    """A command that works on no tower, so takes no --tower."""

    takes_tower = False


class _ServingCommand(_Command):
    """A command that serves until it is stopped and returns no data, so takes no --json."""

    takes_json = False


class _Group(_Command, click.Group):
    """A group that is a command by itself too."""


def _fail(ctx: click.Context, error: KarazhanError, code: int) -> NoReturn:
    click.echo(f"karazhan: {error}", err=True)
    ctx.exit(code)


def _show(document: dict[str, object], as_json: bool, text: str) -> None:
    """Print the result: the JSON document, or the human text."""
    click.echo(json.dumps(document, indent=2) if as_json else text)


def _rows(rows: list[tuple[str, str]]) -> str:
    return "\n".join(f"{label:<12}{value}" for label, value in rows)


def _table(
    header: tuple[str, ...], rows: list[tuple[str, ...]], right: frozenset[int] = frozenset()
) -> str:
    """Columns of text, two spaces apart; the columns in ``right`` are right-aligned."""
    widths = [max(len(cell) for cell in column) for column in zip(header, *rows, strict=True)]
    return "\n".join(
        "  ".join(
            cell.rjust(width) if i in right else cell.ljust(width)
            for i, (cell, width) in enumerate(zip(row, widths, strict=True))
        ).rstrip()
        for row in (header, *rows)
    )


def _count(count: int, word: str) -> str:
    """``1 document``, ``2 documents``: the word is regular."""
    return f"{count} {word}{'' if count == 1 else 's'}"


def _backups_note(count: int) -> str:
    """The note after a purge: backups made earlier may still hold what it removed."""
    return (
        f"karazhan: {_count(count, 'backup')} in {DIRECTORY_NAME}/{BACKUPS_NAME}/"
        f" {'predates' if count == 1 else 'predate'} this purge and may still hold the removed text"
    )


def _sources_text(sources: list[SourceInfo]) -> str:
    if not sources:
        return 'no sources; add one with "karazhan source add PATH"'
    return _table(
        ("name", "kind", "documents", "synced", "location"),
        [
            (s.name, s.kind, str(s.documents), s.synced_at or "never", str(s.location))
            for s in sources
        ],
    )


def _vectors_text(status: Status) -> str:
    text = str(status.vectors)
    if status.truncated_vectors:
        text += f", {status.truncated_vectors} of the start of a passage only"
    if status.stale_vectors:
        text += f', {status.stale_vectors} stale: run "karazhan sync --reembed"'
    return text


def _status_text(status: Status) -> str:
    built = ", ".join(
        f"{part} {json.dumps(value) if value else '-'}"
        for part, value in status.fingerprint.items()
    )
    return _rows(
        [
            ("tower", str(status.tower)),
            ("schema", f"{status.tower_schema_version} (current)"),
            ("size", size_text(status.size_bytes)),
            ("sources", str(status.sources)),
            ("documents", str(status.documents)),
            ("passages", str(status.passages)),
            ("vectors", _vectors_text(status)),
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
        for handler in progress.handlers:  # a warning must not land in the middle of that line
            if isinstance(handler, _Progress):
                handler.clear()
        click.echo(f"karazhan: {record.getMessage()}", err=True)


class _Progress(logging.Handler):
    """The progress of a sync, as one line of standard error that each record rewrites."""

    def __init__(self) -> None:
        super().__init__()
        self._width = 0

    def emit(self, record: logging.LogRecord) -> None:
        line = record.getMessage()
        click.echo("\r" + line.ljust(self._width), err=True, nl=False)
        self._width = len(line)

    def clear(self) -> None:
        if self._width:
            click.echo("\r" + " " * self._width + "\r", err=True, nl=False)
            self._width = 0


def _is_terminal() -> bool:
    return sys.stderr.isatty()


@contextmanager
def _progress_line(show: bool) -> Iterator[None]:
    """Show the engine's progress while the block runs, at a terminal and only when ``show``."""
    if not (show and _is_terminal()):
        yield
        return
    handler = _Progress()
    progress.addHandler(handler)
    progress.setLevel(logging.INFO)
    progress.propagate = False  # it is not a diagnostic: _Diagnostics must not print it too
    try:
        yield
    finally:
        progress.removeHandler(handler)
        progress.setLevel(logging.NOTSET)
        progress.propagate = True
        handler.clear()


def _spell_out_unencodable() -> None:
    """Make a character the console cannot encode print as ``\\u65e5``, not raise.

    A redirect on Windows encodes with the code page, which holds few of the characters of indexed
    text. The streams keep their encoding; only what it cannot hold is escaped.
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")


@click.group()
@click.version_option(__version__, prog_name="karazhan", message="%(prog)s %(version)s")
@click.pass_context
def main(ctx: click.Context) -> None:
    """Karazhan: a local-first knowledge library."""
    _spell_out_unencodable()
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
        click.echo(f"karazhan: exported {size_text(result.size_bytes)}, compacted", err=True)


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


@main.command(cls=_Command)
def reindex(tower_path: Path | None, as_json: bool) -> None:
    """Rebuild the search index from the passages in the tower; "doctor" says when to."""
    with Tower.open(tower_path) as tower:
        result: ReindexResult = tower.reindex()
    text = f"rebuilt the search index of {_count(result.passages, 'passage')}"
    _show(result.to_dict(), as_json, text)


@main.group()
def source() -> None:
    """Register the folders and git work trees a tower indexes."""


@source.command("add", cls=_Command)
@click.argument("path", type=click.Path(path_type=Path))
@click.option("--name", help="The source's name. Default: the folder's name.")
@click.option(
    "--kind",
    type=click.Choice([AUTO, *sorted(SOURCES)]),
    default=AUTO,
    show_default=True,
    help="auto picks git at the top of a git work tree, else directory.",
)
def source_add(
    tower_path: Path | None, as_json: bool, path: Path, name: str | None, kind: str
) -> None:
    """Register PATH as a source; nothing is read from it until a sync."""
    with Tower.open(tower_path) as tower:
        added = tower.add_source(path, name=name, kind=kind)
    text = f"added source {added.name} ({added.kind}) {added.location}"
    _show(added.to_dict(), as_json, text)


@source.command("list", cls=_Command)
def source_list(tower_path: Path | None, as_json: bool) -> None:
    """List the sources with their document counts and when each was last synced."""
    with Tower.open(tower_path) as tower:
        sources = tower.sources()
    _show(sources_to_dict(sources), as_json, _sources_text(sources))


@source.command("remove", cls=_Command)
@click.argument("name")
def source_remove(tower_path: Path | None, as_json: bool, name: str) -> None:
    """Remove the source NAME and its documents and passages from the tower; files stay."""
    with Tower.open(tower_path) as tower:
        removed = tower.remove_source(name)
    _show(
        removed.to_dict(),
        as_json,
        f"removed source {removed.name} ({_count(removed.documents, 'document')})",
    )


@source.command("move", cls=_Command)
@click.argument("name")
@click.argument("path", type=click.Path(path_type=Path))
def source_move(tower_path: Path | None, as_json: bool, name: str, path: Path) -> None:
    """Say that the folder of the source NAME is now at PATH; nothing is read until a sync."""
    with Tower.open(tower_path) as tower:
        moved = tower.move_source(name, path)
    _show(moved.to_dict(), as_json, f"moved source {moved.name} to {moved.location}")
    if not as_json:
        click.echo(
            'karazhan: nothing was read; "karazhan sync --dry-run" shows what the next sync would'
            " change",
            err=True,
        )


def _revision_text(revision: str | None, dirty: bool | None) -> str:
    if revision is None:
        return "-"
    return f"{revision[:7]} (dirty)" if dirty else revision[:7]


def _sync_text(report: SyncReport, verbose: bool) -> str:
    if not report.sources:
        return 'no sources; add one with "karazhan source add PATH"'

    def counts(*numbers: int) -> tuple[str, ...]:
        return tuple(str(number) for number in numbers)

    rows = [
        (
            s.name,
            *counts(
                s.added,
                s.changed,
                s.renamed,
                s.removed,
                s.unchanged,
                len(s.skipped),
                s.redacted,
                s.passages,
            ),
            _revision_text(s.revision, s.revision_dirty),
        )
        for s in report.sources
    ]
    rows.append(
        (
            "total",
            *counts(
                report.added,
                report.changed,
                report.renamed,
                report.removed,
                report.unchanged,
                report.skipped,
                report.redacted,
                report.passages,
            ),
            "",
        )
    )
    header = (
        "source",
        "added",
        "changed",
        "renamed",
        "removed",
        "unchanged",
        "skipped",
        "redacted",
        "passages",
        "revision",
    )
    text = _table(header, rows, right=frozenset(range(1, 9)))
    if report.embedding is not None:
        embedded = report.embedding
        text += (
            f"\nembedded {_count(embedded.embedded, 'passage')} with {embedded.model}"
            f" ({_count(embedded.vectors, 'vector')})"
        )
    if verbose:
        text += "\n\n" + "\n".join(
            f"{s.name}: {s.ignored} ignored, {s.unsupported} unsupported,"
            f" {sum(file.reason == SYMLINK_OUTSIDE for file in s.skipped)} symbolic links,"
            f" {len(s.fallback_encoding)} fallback encodings,"
            f" {s.oversized_passages} oversized passages"
            for s in report.sources
        )
    return text


def _echo_redactions(source_report: SourceSync) -> None:
    """One line on standard error for each document with secrets redacted: how many, which rules."""
    by_path: dict[str, list[str]] = {}
    for item in source_report.redactions:
        by_path.setdefault(item.path, []).append(item.rule)
    for path, rules in by_path.items():
        where = f"{source_report.name}/{path}"
        click.echo(
            f"karazhan: redacted {len(rules)} in {where} ({', '.join(sorted(set(rules)))})",
            err=True,
        )


@main.command(cls=_Command)
@click.argument("names", nargs=-1, metavar="[NAME]...")
@click.option("--dry-run", is_flag=True, help="Report what would change and write nothing.")
@click.option(
    "--verbose",
    is_flag=True,
    help="Also count the ignored files, unsupported types, symbolic links, fallback encodings and"
    " oversized passages of each source, and list the files with secrets redacted.",
)
@click.option(
    "--reembed",
    is_flag=True,
    help="Delete every vector and embed all passages again, as after a change of model.",
)
def sync(
    tower_path: Path | None,
    as_json: bool,
    names: tuple[str, ...],
    dry_run: bool,
    verbose: bool,
    reembed: bool,
) -> None:
    """Bring the index up to date with the sources: all of them, or the NAMEs given.

    Then embed the passages that have no vector, when an embedding model is there to do it.
    Exits 1 if a whole source could not be read, after syncing the others.
    """
    if reembed and dry_run:
        raise click.UsageError("--reembed and --dry-run cannot be used together")
    with _progress_line(not as_json), Tower.open(tower_path) as tower:
        report = tower.sync(names or None, dry_run=dry_run, reembed=reembed)
    _show(report.to_dict(), as_json, _sync_text(report, verbose))
    if not as_json:
        for source_report in report.sources:
            for file in source_report.skipped:
                where = f"{source_report.name}/{file.path}" if file.path else source_report.name
                click.echo(f"karazhan: skipped {where}: {file.detail}", err=True)
                if not file.path:  # the whole source: its folder may have moved
                    click.echo(
                        f"karazhan: if the folder of {printable(source_report.name)} moved, run"
                        ' "karazhan source move NAME PATH"',
                        err=True,
                    )
            if verbose:
                _echo_redactions(source_report)
        if dry_run:
            click.echo("karazhan: dry run: nothing was written", err=True)
    if not report.ok:
        raise click.exceptions.Exit(EXIT_FAILURE)


def _search_text(results: Sequence[SearchResult]) -> str:
    """Each result as its citation, heading path and indented snippet, then the citations of the
    passages left out as near duplicates, a blank line apart.

    Control characters of the indexed text are spelled out, so a document cannot drive the terminal.
    """
    blocks = []
    for result in results:
        heading = printable(" > ".join(result.heading_path))
        citation = printable(result.citation)
        lines = [f"{citation}  {heading}" if heading else citation]
        snippet = printable(" ".join(result.snippet.split()))
        lines.append(textwrap.fill(snippet, width=78, initial_indent="  ", subsequent_indent="  "))
        if result.duplicates:
            named = ", ".join(map(printable, result.duplicates[:SHOWN_DUPLICATES]))
            more = len(result.duplicates) - SHOWN_DUPLICATES
            lines.append(f"  also in {named}" + (f" and {more} more" if more > 0 else ""))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


@main.command(cls=_Command)
@click.argument("query")
@click.option(
    "-n",
    "--limit",
    type=click.IntRange(min=1, max=MAX_LIMIT),
    default=10,
    show_default=True,
    help="The most results to show.",
)
@click.option(
    "--source",
    "sources",
    multiple=True,
    metavar="NAME",
    help="Only passages of this source; repeat for several.",
)
@click.option(
    "--path",
    "paths",
    multiple=True,
    metavar="GLOB",
    help="Only passages of documents whose path in their source matches this glob (case-sensitive;"
    " * also matches /); repeat for several.",
)
@click.option(
    "--type",
    "types",
    multiple=True,
    type=click.Choice(sorted(PARSERS)),
    help="Only passages of documents of this file type; repeat for several.",
)
@click.option(
    "--mode",
    type=click.Choice(SEARCH_MODES),
    default=SEARCH_MODES[0],
    show_default=True,
    help="lexical searches by the words of QUERY; vector by its meaning, with the embedding model;"
    " hybrid by both, their rankings fused; auto is hybrid when the tower's vectors can be used,"
    " else lexical.",
)
@click.option(
    "--budget",
    type=click.IntRange(min=1, max=MAX_LIMIT),
    default=BUDGET,
    show_default=True,
    metavar="WORDS",
    help="The most words of passage text in all the results; one that does not fit is left out"
    " whole, and the best one always stays.",
)
@click.option(
    "--markdown",
    "as_markdown",
    is_flag=True,
    help="Print the passages in full as Markdown to paste into a prompt.",
)
def search(
    tower_path: Path | None,
    as_json: bool,
    query: str,
    limit: int,
    sources: tuple[str, ...],
    paths: tuple[str, ...],
    types: tuple[str, ...],
    mode: str,
    budget: int,
    as_markdown: bool,
) -> None:
    """Find the passages that best answer QUERY, each with its citation.

    Neighbouring passages of a document are shown as one result, and of nearly identical passages
    only one, which names the others. A document gets at most three results, unless the others
    do not fill the list.

    When the tower has vectors that can be used, QUERY is searched by its words and by its
    meaning, and the two rankings are fused; else by its words. --mode picks one way.

    By its words, a passage must hold every word of QUERY; when too few do, passages with some
    of the words fill the rest. "Words in quotes" are a phrase and a word ending in * is a
    prefix. By its meaning, the passages nearest QUERY are found, among those
    that have a vector, whether they share a word with it or not.

    The filters combine: a passage must match one value of each filter given. A QUERY that starts
    with - needs -- before it: karazhan search -- "-the".
    """
    if as_markdown and as_json:
        raise click.UsageError("--markdown and --json cannot be used together")
    with Tower.open(tower_path) as tower:
        started = time.perf_counter()
        results = tower.search(
            query,
            limit=limit,
            sources=sources,
            paths=paths,
            types=types,
            mode=mode,
            budget=budget,
        )
        milliseconds = int((time.perf_counter() - started) * 1000)
    if as_json:
        _show(results.to_dict(), True, "")
        return
    if not results:
        click.echo(f'karazhan: no passage matches "{printable(query)}"', err=True)
        return
    if as_markdown:
        click.echo(results.to_markdown(), nl=False)
    else:
        click.echo(_search_text(results))
    if results.omitted:
        click.echo(
            f"karazhan: {_count(len(results.omitted), 'result')} left out by the budget of"
            f" {_count(budget, 'word')}; raise it with --budget",
            err=True,
        )
    if _is_terminal():
        found = f"Medivh found {_count(len(results), 'result')} in {milliseconds} ms"
        click.echo(f"{found} ({results.mode})", err=True)


def _read_text(found: DocumentText) -> str:
    """The citation, then each section's heading path and its text, a blank line apart."""
    blocks = [printable(found.citation)]
    for section in found.sections:
        heading = printable(" > ".join(section.heading_path))
        text = printable(section.text, keep="\n\t")
        blocks.append(f"{heading}\n{text}" if heading else text)
    return "\n\n".join(blocks)


@main.command(cls=_Command)
@click.argument("citation")
@click.option(
    "--from-passage",
    type=click.IntRange(min=1, max=MAX_LIMIT),
    default=1,
    show_default=True,
    metavar="N",
    help="Start at the Nth passage of the document, to go on where a budget ended.",
)
@click.option(
    "--budget",
    type=click.IntRange(min=1, max=MAX_LIMIT),
    default=BUDGET,
    show_default=True,
    metavar="WORDS",
    help="The most words of passage text to read; passages are never cut, and the first is always"
    " read.",
)
@click.option(
    "--markdown",
    "as_markdown",
    is_flag=True,
    help="Print the text as Markdown to paste into a prompt.",
)
def read(
    tower_path: Path | None,
    as_json: bool,
    citation: str,
    from_passage: int,
    budget: int,
    as_markdown: bool,
) -> None:
    """Read the stored text of the document CITATION names, as a search result cites it.

    CITATION is SOURCE/PATH, and then :LINE or :START-END to read only the passages that touch
    those lines. The text is what the last sync stored: no file is opened.
    """
    if as_markdown and as_json:
        raise click.UsageError("--markdown and --json cannot be used together")
    with Tower.open(tower_path) as tower:
        found = tower.read(citation, from_passage=from_passage, budget=budget)
    if as_json:
        _show(found.to_dict(), True, "")
        return
    if as_markdown:
        click.echo(found.to_markdown(), nl=False)
    else:
        click.echo(_read_text(found))
    if found.next_passage is not None:
        click.echo(
            f"karazhan: there is more; go on with --from-passage {found.next_passage}", err=True
        )


@main.command(cls=_ServingCommand)
def serve(tower_path: Path | None) -> None:
    """Serve the tower to an MCP client over standard input and output, until the input ends.

    The client gets three tools: search, read and list_sources. The tower is opened for reading
    only. It needs the mcp extra: pip install 'karazhan[mcp]'.
    """
    from karazhan import _netherspite  # only here: it imports the SDK of the extra

    with _netherspite.tower_server(tower_path) as server:
        if _is_terminal():
            banner = "Netherspite serves the tower over MCP, read-only"
            if _input_is_terminal():
                banner += "; it waits for an MCP client on standard input"
            click.echo(banner, err=True)
        _netherspite.serve_stdio(server)


def _purge_text(report: PurgeReport, verb: str) -> str:
    return (
        f"{verb} {_count(len(report.documents), 'document')} ({_count(report.passages, 'passage')})"
        f" from {_count(len(report.sources), 'source')}"
    )


def _input_is_terminal() -> bool:
    return sys.stdin.isatty()


def _confirm_purge(plan: PurgeReport) -> None:
    """Ask on standard error, and raise unless the answer is y or yes: the default is no."""
    if not _input_is_terminal():
        raise KarazhanError("purge needs --yes when not run at a terminal")
    where = (
        f'source "{plan.sources[0]}"'
        if len(plan.sources) == 1
        else _count(len(plan.sources), "source")
    )
    documents = _count(len(plan.documents), "document")
    question = (
        f"karazhan: purge {documents} ({_count(plan.passages, 'passage')})"
        f" from {where}? This cannot be undone. [y/N]"
    )
    # Not click.prompt: before click 8.4 it writes a space to standard output (it calls input(" ")).
    click.echo(f"{question}: ", err=True, nl=False)
    try:
        answer = sys.stdin.readline()  # "" at the end of the input
    except KeyboardInterrupt:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        raise KarazhanError("purge cancelled; nothing was removed")


@main.command(cls=_Command)
@click.option("--source", "source_name", metavar="NAME", help="Purge this source whole, or narrow.")
@click.option(
    "--path",
    "glob",
    metavar="GLOB",
    help="Purge the documents whose path in the source matches this glob (case-sensitive; * also"
    " matches /).",
)
@click.option(
    "--text",
    metavar="TEXT",
    help="Purge every document whose title, headings or passages contain this exact text"
    " (case-sensitive). File paths are not matched, but a document that names no title has its file"
    " name as its title.",
)
@click.option("--yes", is_flag=True, help="Do not ask first.")
@click.option("--dry-run", is_flag=True, help="List what would be removed and write nothing.")
def purge(
    tower_path: Path | None,
    as_json: bool,
    source_name: str | None,
    glob: str | None,
    text: str | None,
    yes: bool,
    dry_run: bool,
) -> None:
    """Remove a source, documents by path or by text from the tower, and from the file itself.

    Choose --source NAME alone, --path GLOB (with --source to narrow it) or --text TEXT (likewise).
    The tower's file is compacted afterwards, so the removed text is not left in its free pages or
    its write-ahead log. The files in the source stay: after a --path or --text purge the next sync
    indexes them again unless they are ignored.
    """
    if source_name is None and glob is None and text is None:
        raise click.UsageError("purge needs --source, --path or --text")
    if glob is not None and text is not None:
        raise click.UsageError("--path and --text cannot be used together")
    if glob == "" or text == "":
        raise click.UsageError("--path and --text must not be empty")
    backups = 0
    with Tower.open(tower_path) as tower:
        plan = tower.purge(source=source_name, path=glob, text=text, dry_run=True)
        if dry_run or not plan.sources:
            report = plan if dry_run else replace(plan, dry_run=False)
        else:
            if not yes:
                _confirm_purge(plan)
            # Not the public purge: it removes only what the answer was for (see Tower._purge);
            # with --yes nothing was asked, so there is no answer to hold the selection to.
            report = tower._purge(
                source_name, glob, text, dry_run=False, confirmed=None if yes else plan
            )
            backups = tower._backup_count() if report.documents else 0
    if as_json:
        _show(report.to_dict(), True, "")
        return
    if dry_run:
        for document in report.documents:
            click.echo(f"{document.source}/{document.path}")
    click.echo(_purge_text(report, "would purge" if dry_run else "purged"))
    if dry_run:
        click.echo("karazhan: dry run: nothing was written", err=True)
    elif report.documents and (glob is not None or text is not None):
        click.echo(
            "karazhan: the files are still in the source; the next sync indexes them again"
            " unless they are ignored",
            err=True,
        )
    if backups:
        click.echo(_backups_note(backups), err=True)


def _label(metric: str) -> str:
    return metric.replace("_at_", "@")


def _value(value: float | None) -> str:
    return "-" if value is None else f"{value:.3f}"


def _verdict(difference: Difference) -> str:
    if difference.worse:
        return "worse"
    return "better" if difference.better else "no significant change"


def _comparison_row(stratum: str, metric: str, found: Difference) -> tuple[str, ...]:
    return (
        printable(stratum),
        _label(metric),
        _value(found.before),
        _value(found.after),
        f"{found.difference:+.3f}",
        f"{found.low:+.3f} to {found.high:+.3f}",
        _verdict(found),
    )


def _comparison_text(comparison: EvalComparison) -> str:
    """Every metric overall, and before that the nDCG of each stratum when there are several."""
    if not comparison.overall:
        return "nothing to compare: no question has an answer"
    several = comparison.strata if len(comparison.strata) > 1 else {}
    rows = [
        _comparison_row(name, "ndcg_at_10", found["ndcg_at_10"]) for name, found in several.items()
    ]
    rows += [
        _comparison_row(OVERALL, metric, found) for metric, found in comparison.overall.items()
    ]
    header = ("stratum", "metric", "before", "after", "difference", "95% interval", "verdict")
    return _table(header, rows, right=frozenset(range(2, 5)))


def _short_fingerprint(fingerprint: dict[str, object]) -> str:
    """Twelve characters that stand for what a tower was built with; ``--json`` has it whole."""
    return hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()[:12]


def _fingerprint_note(before: dict[str, object], after: dict[str, object]) -> str | None:
    """What to say when a baseline was scored against a tower built another way, else None."""
    differ = [
        printable(key) for key in sorted({*before, *after}) if before.get(key) != after.get(key)
    ]
    if not differ:
        return None
    return f"note: the baseline's fingerprint differs from this one in {', '.join(differ)}"


def _eval_text(
    report: EvalReport, earlier: EvalReport | None, comparison: EvalComparison | None
) -> str:
    name = report.set_name
    if report.set_version is not None:
        name = f"{name} {report.set_version}"
    strata = report.strata
    groups = [*strata.items()] if len(strata) > 1 else []
    groups.append((OVERALL, report.overall))
    header = ("stratum", "questions", *map(_label, METRICS))
    rows = [
        (
            printable(stratum),
            str(scores.questions),
            *(_value(getattr(scores, metric)) for metric in METRICS),
        )
        for stratum, scores in groups
    ]
    reranked = ""
    if report.reranker is not None:
        reranked = f", reranked by {printable(report.reranker)}"
    lines = [
        f"{printable(name)}, {printable(report.mode)} search{reranked}",
        f"fingerprint {_short_fingerprint(report.fingerprint)}",
        _table(header, rows, right=frozenset(range(1, len(header)))),
    ]
    missing = report.no_answer
    if missing["questions"]:
        lines.append(
            f"no answer: {_count(missing['questions'], 'question')},"
            f" {missing['empty']} returned nothing"
        )
    if earlier is not None and comparison is not None:
        notes = []
        if earlier.mode != report.mode:
            notes.append(
                f"note: the baseline is of {printable(earlier.mode)} search, this run of"
                f" {printable(report.mode)} search"
            )
        if earlier.reranker != report.reranker:
            notes.append(
                f"note: the baseline's reranker is {printable(earlier.reranker or 'none')}, this"
                f" run's is {printable(report.reranker or 'none')}"
            )
        if note := _fingerprint_note(earlier.fingerprint, report.fingerprint):
            notes.append(note)
        lines += ["", *notes, _comparison_text(comparison)]
    return "\n".join(lines)


@main.group("eval", cls=_Group, invoke_without_command=True)
@click.option(
    "--golden",
    type=click.Path(dir_okay=False, readable=False, path_type=Path),
    metavar="FILE",
    help="Score the tower with the questions of this golden file.",
)
@click.option(
    "--set",
    "set_where",
    metavar="SET",
    help="Score an evaluation set in a tower of its own: a folder, or a pulled benchmark's name.",
)
@click.option(
    "--baseline",
    type=click.Path(dir_okay=False, readable=False, path_type=Path),
    metavar="REPORT",
    help="Compare with an earlier --json report of the same questions.",
)
@click.option(
    "--mode",
    type=click.Choice(SEARCH_MODES),
    help=f"The way of searching to score, as for search. Default: {SEARCH_MODES[0]}.",
)
@click.pass_context
def evaluation(
    ctx: click.Context,
    tower_path: Path | None,
    as_json: bool,
    golden: Path | None,
    set_where: str | None,
    baseline: Path | None,
    mode: str | None,
) -> None:
    """Score search against golden questions: --golden FILE or --set SET.

    The exit code is 0 whatever the scores are.
    """
    if ctx.invoked_subcommand is not None:
        if any(value not in (None, False) for value in ctx.params.values()):
            raise click.UsageError(
                f'the options of "eval" do not go before "{ctx.invoked_subcommand}"'
            )
        return
    if (golden is None) == (set_where is None):
        raise click.UsageError("eval needs --golden FILE or --set SET, and not both")
    if set_where is not None and tower_path is not None:
        raise click.UsageError("--tower does not go with --set, which builds a tower of its own")
    earlier = None if baseline is None else load_report(baseline)
    mode = mode or SEARCH_MODES[0]  # not the option's default: "eval pull" must see no option
    if golden is not None:
        with Tower.open(tower_path) as tower:
            report = tower.evaluate(golden, mode=mode)
    else:
        with _progress_line(not as_json):
            report = evaluate_set(str(set_where), mode=mode)
    document = report.to_dict()
    comparison = None
    if earlier is not None:
        comparison = compare(earlier, report)
        document["comparison"] = comparison._fields()
    _show(document, as_json, _eval_text(report, earlier, comparison))


@evaluation.command("pull", cls=_TowerlessCommand)
@click.argument("name", type=click.Choice(list(BENCHMARKS)))
def eval_pull(as_json: bool, name: str) -> None:
    """Download the public benchmark NAME into the cache, for "eval --set NAME".

    It is the one part of an evaluation that uses the network. A benchmark already there is not
    downloaded again.
    """
    benchmark = BENCHMARKS[name]
    downloading = not is_pulled(benchmark_directory(benchmark))
    path = pull_benchmark(name)  # which says what it downloads, once it is about to
    _show(pulled_to_dict(benchmark, path, downloading), as_json, str(path))
    if not (as_json or downloading):
        click.echo(f"karazhan: {name} is already there; nothing was downloaded", err=True)


@main.group("model")
def model_group() -> None:
    """The embedding model that vector search uses."""


@model_group.command("pull", cls=_TowerlessCommand)
@click.argument("name", required=False, type=click.Choice(list(EMBEDDERS)))
def model_pull(as_json: bool, name: str | None) -> None:
    """Download the embedding model NAME, by default the default model, into the cache.

    Nothing downloads a model implicitly. A model already there is not downloaded again.
    """
    model = pinned_model(name)
    downloading = not is_model_pulled(model)
    path = pull_model(model.name)  # which says what it downloads, once it is about to
    _show(model_to_dict(model, path, downloading), as_json, str(path))
    if not (as_json or downloading):
        click.echo(f"karazhan: {model.name} is already there; nothing was downloaded", err=True)
