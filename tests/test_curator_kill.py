"""A sync that is killed halfway leaves a sound tower, and the next sync finishes the job."""

import os
import sqlite3  # noqa: TID251 - reads the documents back from the tower of another process
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from karazhan import Tower
from karazhan._chunker import chunk
from karazhan._parsers import decode, parser_for

DOCUMENTS = 12
KILL_AFTER = 5  # documents committed when the process dies
PARAGRAPH = "a paragraph of plain words for the chunker to work on. " * 6
# The child runs the real command with the store's per-document write wrapped: once KILL_AFTER
# documents are committed it dies at once, with no cleanup, as a kill does. The engine has no hook.
CHILD = """
import os
import sys

from karazhan import _moroes
from karazhan._cli import main

write, committed = _moroes.add_document, 0


def write_then_die(*arguments, **keywords):
    global committed
    write(*arguments, **keywords)
    committed += 1
    if committed == int(sys.argv[2]):
        os._exit(137)


_moroes.add_document = write_then_die
main(["sync", "--tower", sys.argv[1]])
"""


def make_source(root: Path) -> dict[str, str]:
    """Documents of several passages each."""
    root.mkdir()
    texts = {}
    for number in range(DOCUMENTS):
        text = "".join(f"## Section {part}\n\n{PARAGRAPH}\n\n" for part in range(4))
        texts[f"doc{number:04d}.md"] = f"# Document {number}\n\n{text}"
        (root / f"doc{number:04d}.md").write_text(texts[f"doc{number:04d}.md"], encoding="utf-8")
    return texts


@pytest.mark.parametrize("journal_mode", ["wal", "delete"])
def test_a_killed_sync_leaves_a_sound_tower_and_the_next_one_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, journal_mode: str
) -> None:
    monkeypatch.setenv("KARAZHAN_JOURNAL_MODE", journal_mode)
    texts = make_source(tmp_path / "docs")
    with Tower.create(tmp_path) as tower:
        tower.add_source(tmp_path / "docs", name="docs")
        database = tower.path

    process = subprocess.run(  # noqa: S603 - this interpreter, a fixed command
        [sys.executable, "-c", CHILD, str(tmp_path), str(KILL_AFTER)],
        env={**os.environ, "PYTHONUTF8": "1"},
        capture_output=True,
        check=False,
        timeout=120,
    )

    assert process.returncode == 137, process.stderr.decode(errors="replace")
    with Tower.open(tmp_path) as tower:
        assert tower.doctor().ok
        status = tower.status()
        written = status.documents
        assert written == KILL_AFTER
        for path, found in stored_passages(database).items():
            assert found == expected_passages(texts[path]), f"{path} is half written"
        assert len(stored_passages(database)) == written

        [resumed] = tower.sync().sources

        assert (resumed.added, resumed.unchanged, resumed.changed) == (
            DOCUMENTS - written,
            written,
            0,
        )
        assert tower.status().documents == DOCUMENTS
        assert tower.doctor().ok
        assert tower.status().stale_documents == 0
        assert len(stored_passages(database)) == DOCUMENTS
        for path, found in stored_passages(database).items():
            assert found == expected_passages(texts[path]), f"{path} is wrong"


def stored_passages(database: Path) -> dict[str, list[tuple[int, int, str]]]:
    with closing(sqlite3.connect(database)) as raw:
        found: dict[str, list[tuple[int, int, str]]] = {}
        rows = raw.execute(
            "SELECT d.path, p.start_line, p.end_line, p.text FROM documents d"
            " LEFT JOIN passages p ON p.document_id = d.id ORDER BY d.path, p.ordinal"
        )
        for path, start, end, text in rows:
            found.setdefault(path, [])
            if start is not None:
                found[path].append((start, end, text))
        return found


def expected_passages(text: str) -> list[tuple[int, int, str]]:
    """What a whole document holds: its file, parsed and chunked here, not through the sync."""
    parser = parser_for("doc.md")
    assert parser is not None
    decoded = decode(text.encode("utf-8"))[0]
    passages = chunk(parser().parse(decoded, "doc.md"), decoded.split("\n"), verbatim=True)
    return [(p.start_line, p.end_line, p.text) for p in passages]
