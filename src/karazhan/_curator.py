"""The Curator's sync: reads the sources and brings a tower's documents and passages up to date."""

import hashlib
import logging
from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from karazhan import _aran, _moroes
from karazhan._attumen import tokenizer_fingerprint
from karazhan._chunker import CHUNKER_VERSION, Passage, chunk, chunker_fingerprint
from karazhan._errors import reason, size_text
from karazhan._ignore import IgnoreRules
from karazhan._maiden import REDACTION_VERSION, RULESET, redact
from karazhan._moroes import DocumentRecord, StoredDocument, StoredPassage
from karazhan._parsers import (
    FALLBACK_ENCODINGS,
    PARSERS,
    Parser,
    decode,
    looks_binary,
    parser_for,
)
from karazhan._sources import BINARY, SOURCES, TOO_LARGE, UNREADABLE, SkippedFile, SourceFile

if TYPE_CHECKING:
    from karazhan._tower import Layout

# The engine never prints: it logs "syncing NAME: DONE/TOTAL" here, once per file. The Opera listens
# only when standard error is a terminal; unlistened, the logger is off and no record is built.
progress = logging.getLogger(f"{__name__}.progress")

# A file whose modification time is this close to the last sync may have changed again within the
# clock's granularity, as git's "racy" index entries may: its stat data is not trusted.
RACY_NS = 2 * 10**9


@dataclass(frozen=True)
class Redaction:
    """A secret replaced in a document: its path in the source, the rule and the line it was on.

    The secret itself is never recorded.
    """

    path: str
    rule: str
    line: int


@dataclass(frozen=True)
class SourceSync:
    """What a sync did to one source; ``to_dict()`` is its part of the ``--json`` document.

    ``skipped`` are the files a scan or a read left out; ``ignored`` counts those the ignore rules
    removed and ``unsupported`` those no parser handles. ``fallback_encoding`` lists the documents
    read as cp1252 or latin-1, and ``oversized_passages`` counts the passages this sync made that no
    rule could cut under the size cap (a heading is never cut). ``redactions`` lists the secrets
    replaced in the documents this sync read, ``redacted`` counts them. ``passages`` is what the
    source holds after the sync (as it would hold, in a dry run).
    """

    name: str
    kind: str
    revision: str | None
    revision_dirty: bool | None
    added: int
    changed: int
    renamed: int
    removed: int
    unchanged: int
    skipped: tuple[SkippedFile, ...]
    ignored: int
    unsupported: int
    fallback_encoding: tuple[str, ...]
    oversized_passages: int
    redacted: int
    redactions: tuple[Redaction, ...]
    passages: int

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "kind": self.kind,
            "revision": self.revision,
            "revision_dirty": self.revision_dirty,
            "added": self.added,
            "changed": self.changed,
            "renamed": self.renamed,
            "removed": self.removed,
            "unchanged": self.unchanged,
            "skipped": [
                {"path": file.path, "reason": file.reason, "detail": file.detail}
                for file in self.skipped
            ],
            "ignored": self.ignored,
            "unsupported": self.unsupported,
            "fallback_encoding": list(self.fallback_encoding),
            "oversized_passages": self.oversized_passages,
            "redacted": self.redacted,
            "redactions": [
                {"path": item.path, "rule": item.rule, "line": item.line}
                for item in self.redactions
            ],
            "passages": self.passages,
        }


@dataclass
class _Tally:
    """The counts of one source while it is read."""

    added: int = 0
    changed: int = 0
    renamed: int = 0
    unchanged: int = 0
    unsupported: int = 0
    oversized: int = 0
    redactions: list[Redaction] = field(default_factory=list)
    skipped: list[SkippedFile] = field(default_factory=list)
    fallback: list[str] = field(default_factory=list)


def parser_versions() -> dict[str, int]:
    """Each registered parser's current version."""
    return {name: parser.version for name, parser in PARSERS.items()}


def current_fingerprint(previous: dict[str, object]) -> dict[str, object]:
    """``previous`` with the parts a sync builds filled in; the other parts are left as they are."""
    return {
        **previous,
        "parsers": parser_versions(),
        "chunker": chunker_fingerprint(),
        "tokenizer": tokenizer_fingerprint(),
        "redaction": dict(RULESET),
    }


def stale_documents(connection: _moroes.Connection) -> int:
    """How many documents were built by a parser, chunker or redaction other than the current's."""
    return _moroes.stale_documents(
        connection, parser_versions(), CHUNKER_VERSION, REDACTION_VERSION
    )


def _is_current(document: StoredDocument, parser: type[Parser]) -> bool:
    return (
        document.parser == parser.name
        and document.parser_version == parser.version
        and document.chunker_version == CHUNKER_VERSION
        and document.redaction_version == REDACTION_VERSION
    )


def _is_racy(document: StoredDocument) -> bool:
    synced_ns = int(datetime.fromisoformat(document.synced_at).timestamp()) * 10**9
    return synced_ns - document.modified_ns < RACY_NS


def _trusted(document: StoredDocument, file: SourceFile, parser: type[Parser]) -> bool:
    """Whether the stat data says the file is the one stored, so it need not be read."""
    return (
        (document.size, document.modified_ns) == (file.size, file.modified_ns)
        and _is_current(document, parser)
        and not _is_racy(document)
    )


def _read(file: SourceFile, limit: int) -> bytes | SkippedFile:
    """The bytes of a file, or why it is left out: too large (not read), unreadable or binary.

    A skip is never fatal to the sync: it is reported, and a document already indexed stays. A
    file that grew since the scan is read no further than one byte past the limit.
    """
    if file.size > limit:
        detail = f"{size_text(file.size)} is over the {size_text(limit)} limit"
        return SkippedFile(file.path, TOO_LARGE, detail)
    try:
        data = file.read_bytes(limit + 1)
    except OSError as error:
        return SkippedFile(file.path, UNREADABLE, reason(error))
    if len(data) > limit:
        detail = f"grew past the {size_text(limit)} limit since it was scanned"
        return SkippedFile(file.path, TOO_LARGE, detail)
    if looks_binary(data):
        return SkippedFile(
            file.path, BINARY, "looks like a binary file: a NUL byte in the first 8 KiB"
        )
    return data


def _plan(
    existing: Sequence[StoredPassage], passages: Sequence[Passage]
) -> tuple[list[tuple[StoredPassage, Passage]], list[Passage], list[int]]:
    """Match new passages to the stored ones by content, so an unchanged passage keeps its row.

    Returns the kept rows with their new passages, the passages to insert and the rows to drop.
    Equal passages are matched in order.
    """
    waiting: defaultdict[str, deque[StoredPassage]] = defaultdict(deque)
    for stored in existing:
        waiting[stored.content_hash].append(stored)
    kept: list[tuple[StoredPassage, Passage]] = []
    inserted: list[Passage] = []
    for passage in passages:
        queue = waiting.get(passage.content_hash)
        if not queue:
            inserted.append(passage)
            continue
        kept.append((queue.popleft(), passage))
    dropped = [stored.id for queue in waiting.values() for stored in queue]
    return kept, inserted, dropped


def _moved(stored: StoredPassage, passage: Passage) -> bool:
    """Whether a kept passage is at another place than its row says."""
    return (stored.ordinal, stored.start_line, stored.end_line) != (
        passage.ordinal,
        passage.start_line,
        passage.end_line,
    )


def _covered(path: str, skipped: Sequence[SkippedFile]) -> bool:
    """Whether a skipped file or directory is ``path`` or holds it: what is not seen is not gone."""
    return any(not s.path or path == s.path or path.startswith(f"{s.path}/") for s in skipped)


@dataclass
class _Sync:
    """The sync of one source: its connection, whether it writes, and what it has found so far."""

    connection: _moroes.Connection
    source: _moroes.SyncSource
    dry_run: bool
    limit: int  # the largest file, in bytes, that is read
    stored: dict[str, StoredDocument]
    tally: _Tally = field(default_factory=_Tally)
    passages: int = 0  # the source's passages as they stand, as the sync goes

    def file(
        self, file: SourceFile, parser: type[Parser], gone: dict[str, deque[StoredDocument]]
    ) -> None:
        document = self.stored.get(file.path)
        if document and _trusted(document, file, parser):
            self.tally.unchanged += 1
            self._note_encoding(file.path, document.encoding)
            return
        data = _read(file, self.limit)
        if isinstance(data, SkippedFile):
            self.tally.skipped.append(data)
            if document:
                self._note_encoding(file.path, document.encoding)
            return
        content_hash = hashlib.sha256(data).hexdigest()
        renamed = False
        if document is None and gone.get(content_hash):
            # The same content under a path that left the source: the document moved.
            document, renamed = gone[content_hash].popleft(), True
        # A renamed document is read again: a redaction rule may depend on the path, and the new
        # path is not the one the text was redacted under. Its passages keep their rows by content.
        if (
            document
            and not renamed
            and document.content_hash == content_hash
            and _is_current(document, parser)
        ):
            if not self.dry_run:
                _moroes.restat_document(self.connection, document.id, file.size, file.modified_ns)
            self.tally.unchanged += 1
            self._note_encoding(file.path, document.encoding)
            return
        self._parse(file, parser, data, content_hash, document, renamed)

    def _parse(
        self,
        file: SourceFile,
        parser: type[Parser],
        data: bytes,
        content_hash: str,
        document: StoredDocument | None,
        renamed: bool,
    ) -> None:
        text, encoding = decode(data)
        # Before anything reads the text, so titles, blocks and passages never hold a secret.
        text, findings = redact(text, file.path)
        parsed = parser().parse(text, f"{self.source.name}/{file.path}")
        passages = chunk(parsed, text.split("\n"), verbatim=parser.verbatim)
        record = DocumentRecord(
            file.path,
            content_hash,
            file.size,
            file.modified_ns,
            parser.name,
            parser.version,
            CHUNKER_VERSION,
            _moroes.storable(parsed.title),  # as it is stored, to tell whether it changed
            encoding,
            REDACTION_VERSION,
        )
        self._note_encoding(file.path, encoding)
        self.tally.redactions += [Redaction(file.path, item.rule, item.line) for item in findings]
        self.tally.oversized += sum(passage.oversized for passage in passages)
        if document is None:
            if not self.dry_run:
                _moroes.add_document(self.connection, self.source.id, record, passages)
            self.tally.added += 1
            self.passages += len(passages)
            return
        kept, inserted, dropped = _plan(
            _moroes.stored_passages(self.connection, document.id), passages
        )
        if not self.dry_run:
            moved = [(stored.id, new) for stored, new in kept if _moved(stored, new)]
            retitled = [
                stored.id
                for stored, new in kept
                if _aran.retitled(
                    (document.title, document.path),
                    (record.title, record.path),
                    [_moroes.storable(heading) for heading in new.heading_path],
                )
            ]
            _moroes.rewrite_document(
                self.connection, document.id, record, moved, inserted, dropped, retitled
            )
        self.tally.renamed += renamed
        self.tally.changed += not renamed
        self.passages += len(passages) - document.passages

    def _note_encoding(self, path: str, encoding: str) -> None:
        if encoding in FALLBACK_ENCODINGS:
            self.tally.fallback.append(path)


def _sync_source(
    connection: _moroes.Connection, source: _moroes.SyncSource, *, dry_run: bool, limit: int
) -> SourceSync:
    scan = SOURCES[source.kind](source.location, {}).scan(IgnoreRules())
    stored = _moroes.stored_documents(connection, source.id)
    work = _Sync(connection, source, dry_run, limit, stored)
    work.passages = sum(document.passages for document in stored.values())
    candidates: list[tuple[SourceFile, type[Parser]]] = []
    for file in scan.files:
        parser = parser_for(file.path)
        if parser is None:
            work.tally.unsupported += 1
        else:
            candidates.append((file, parser))
    present = {file.path for file, _ in candidates}
    # Documents whose path left the source, by content: a new path with the same content is a move.
    gone: dict[str, deque[StoredDocument]] = defaultdict(deque)
    for path, document in stored.items():
        if path not in present and not _covered(path, scan.skipped):
            gone[document.content_hash].append(document)
    for done, (file, parser) in enumerate(candidates, start=1):
        work.file(file, parser, gone)
        progress.info("syncing %s: %d/%d", source.name, done, len(candidates))
    removed = [document for queue in gone.values() for document in queue]
    # A root that could not be opened was not read: nothing is known of it, so it is not stamped.
    if not dry_run and not any(not skip.path for skip in scan.skipped):
        _moroes.finish_source(
            connection,
            source.id,
            [document.id for document in removed],
            scan.revision,
            scan.revision_dirty,
        )
    tally = work.tally
    return SourceSync(
        name=source.name,
        kind=source.kind,
        revision=scan.revision,
        revision_dirty=scan.revision_dirty,
        added=tally.added,
        changed=tally.changed,
        renamed=tally.renamed,
        removed=len(removed),
        unchanged=tally.unchanged,
        skipped=tuple(sorted([*scan.skipped, *tally.skipped], key=lambda file: file.path)),
        ignored=scan.ignored,
        unsupported=tally.unsupported,
        fallback_encoding=tuple(sorted(tally.fallback)),
        oversized_passages=tally.oversized,
        redacted=len(tally.redactions),
        redactions=tuple(tally.redactions),
        passages=work.passages - sum(document.passages for document in removed),
    )


def sync(
    connection: _moroes.Connection,
    layout: "Layout",
    names: Sequence[str] | None,
    *,
    dry_run: bool,
    max_file_size: int,
) -> list[SourceSync]:
    """Bring the documents of the sources up to date; the caller holds the writer unless a dry run.

    Each document is written in a transaction of its own, so a sync that stops halfway leaves a
    consistent tower and the next one carries on. A dry run reads the same and writes nothing.
    """
    sources = _moroes.sync_sources(connection, names)
    if sources and not dry_run:
        previous = _moroes.read_fingerprint(connection, layout)
        if (current := current_fingerprint(previous)) != previous:
            _moroes.write_fingerprint(connection, current)
    return [
        _sync_source(connection, source, dry_run=dry_run, limit=max_file_size) for source in sources
    ]
