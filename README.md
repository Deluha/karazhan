# Karazhan

A local-first knowledge library: it indexes the documents you already have into one SQLite file and answers
questions with ranked, cited passages, from a command line, a Python API and an MCP server, so that AI coding
agents can consult your library instead of guessing.

**Status: pre-alpha.** The engineering base and the store are in place; ingestion and search arrive phase
by phase as planned in [`ROADMAP.md`](https://github.com/Deluha/karazhan/blob/main/ROADMAP.md). Today
you can create a tower, look at it, check it, copy it and migrate it; nothing indexes yet.

Karazhan is an independent open source project, named after the legendary raid as an homage. It is
not affiliated with or endorsed by Blizzard Entertainment, and it has nothing to do with World of Warcraft.

## What sets it apart

- **One file, no services.** A library is a single SQLite database, a *tower*. No server, no vector database,
  no account.
- **Offline by default.** Indexing and search make no network call. Nothing leaves the machine unless a
  remote source or a model download is switched on explicitly.
- **Every result is cited.** A passage carries its document, heading path, line range and the version of the
  content it was read from.
- **Retrieval quality is measured.** A built-in evaluation harness scores retrieval against golden questions,
  and CI fails a change that makes the scores significantly worse.

## Install

Karazhan needs Python 3.11 or later and an SQLite library of version 3.37.2 or later with FTS5, which the
Python builds of python.org, Linux distributions and Homebrew include. No release is published yet; to try
the current state, install from a clone:

```bash
pip install .
```

## Quick start

```bash
karazhan init              # create a tower in the current directory
karazhan status            # what it holds: counts, size, how it was built, what is stale
karazhan doctor            # integrity, orphan and meta rows, journal, permissions and location checks
                           # (add --verbose to list SQLite's compile options)
karazhan export notes.db   # one compacted, self-contained copy: the supported way to copy a tower
karazhan migrate           # bring a tower up to this version and its configuration, after a backup
```

Every command takes `--tower DIR` (the directory that holds `.karazhan/`) and `--json` (one JSON document
on standard output, carrying `schema_version`). Results go to standard output; messages and errors go to
standard error, as `karazhan: ...`. From Python:

```python
from karazhan import Tower

with Tower.create("notes") as tower:  # or Tower.open(): the same discovery as the command line
    print(tower.status().to_dict())  # the same document as `karazhan status --json`
```

### Where a tower lives

`karazhan init` makes `.karazhan/` in the directory `--tower DIR` names, else the one `KARAZHAN_TOWER`
names, else the current directory: `tower.db` (the library, one SQLite file), `config.toml` and a
`.gitignore` that holds `*`, so a tower, which holds the text of your files, is not committed by accident.
The tower appears all at once or not at all, so an interrupted `init` can simply be run again. Every other
command finds the tower the way git finds a repository: `--tower DIR`, then the `KARAZHAN_TOWER`
environment variable, then the nearest `.karazhan/` in the current directory or above it. Copy a tower
with `karazhan export`, not with `cp`.

The directory is readable by its owner only (mode `0700`, the database `0600`). On Windows those bits mean
little: files inherit the permissions of the folder that holds them, and Karazhan claims no guard there.

A command that writes (`init`, `migrate`) holds a lock on `.karazhan/write.lock`; a second one
waits five seconds and then fails with a message. `export` only reads: it takes no lock and copies one
consistent snapshot, even while another command writes.

A tower uses write-ahead logging, in which reading never waits for a writer. Where the location does not
support it, `auto` falls back to a rollback journal (`journal_mode = "delete"`), in which a reader and a
writer can make each other wait. Karazhan detects a network drive on a best-effort basis, on Linux and
Windows but not on macOS; where it cannot tell, or tells wrongly, set `journal_mode = "delete"` in
`config.toml` by hand.

The journal mode is applied when `init` creates the tower and by `karazhan migrate`, the command that
brings a tower up to this Karazhan and its configuration: it also switches the mode to the configured one
when the schema is already current, and says so on standard error. After you change `journal_mode` or move
a tower, `doctor` warns that the tower's mode differs from the configured one and names `karazhan migrate`.
Switching out of write-ahead logging needs every other process to have closed the tower, and switching
into it needs that none is reading at that moment; otherwise `auto` keeps the current mode and warns, and
an explicit `wal` or `delete` fails. `auto` moves a tower out of write-ahead logging (on a network drive)
but never into it, as SQLite may have refused it where the tower lives: to move a tower into write-ahead
logging, set `journal_mode = "wal"` and run `karazhan migrate`.

### Configuration

`.karazhan/config.toml` has one key; an environment variable overrides the file, and an unknown key is an
error.

| Key | Values | Environment variable | Default |
|---|---|---|---|
| `[store] journal_mode` | `auto`, `wal`, `delete` | `KARAZHAN_JOURNAL_MODE` | `auto` |

`auto` uses write-ahead logging, and a rollback journal (`delete`) where the location does not support it
or looks like a network drive; `wal` and `delete` set the mode by hand.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Success (`doctor` also exits 0 with warnings) |
| 1 | Failure: no tower found, a tower already there, a file that is not a tower, a tower of a newer version, another process using the tower, SQLite too old or without FTS5, a bad configuration, an export target that exists, or a failed `doctor` check |
| 2 | Usage error |
| 3 | The tower is of an older version: run `karazhan migrate` (every command but `migrate` stops with this) |

## Codenames

Each system is named after a figure or encounter of Karazhan, the tower of the Guardian Medivh. Codenames
appear in the docs, in internal module names and in banners on standard error; commands, flags,
configuration keys, the Python API, MCP tools and output fields always use plain words.

| Codename | System |
|---|---|
| **Medivh** | The query engine: builds the query, runs the lexical and vector searches, fuses their results and returns cited passages |
| **The Curator** | Ingestion: sources, parsers, chunking, ignore rules, change detection, incremental sync |
| **Moroes** | The store: the SQLite schema, migrations, configuration and housekeeping; the only code that writes to a tower |
| **Attumen** | Lexical search: the full-text index and BM25 ranking |
| **Shade of Aran** | Embeddings and vector search |
| **Chess Event** | Evaluation: golden question sets, retrieval metrics, the regression gate |
| **Maiden of Virtue** | Hygiene: secret redaction at ingestion, purge, the read-only guarantee towards sources |
| **Netherspite** | The MCP server |
| **Opera** | The command line |

## Stability

Public is what `karazhan` exports in `__all__`, the commands and flags, the configuration keys, the exit
codes, the `--json` output and the MCP tools; everything else is private. While the version is 0.x a minor
release may break a public item, with a release-notes entry. Machine-readable output carries
`schema_version`. A newer Karazhan opens and migrates any older tower; there is no downgrade.

## Documentation

| Document | For |
|---|---|
| `README.md` (this file) | Users: what Karazhan is, how to install and use it, what is public |
| [`CONTRIBUTING.md`](https://github.com/Deluha/karazhan/blob/main/CONTRIBUTING.md) | Contributors: set-up, QA gates, the pull request flow |
| [`AGENTS.md`](https://github.com/Deluha/karazhan/blob/main/AGENTS.md) | Coding agents: the contract they follow here; `CLAUDE.md` imports it for Claude Code, and `.claude/` holds the detail |
| [`ROADMAP.md`](https://github.com/Deluha/karazhan/blob/main/ROADMAP.md) | What is planned, phase by phase, with the owner's decisions |
| [`RELEASE_NOTES.md`](https://github.com/Deluha/karazhan/blob/main/RELEASE_NOTES.md) | What changed in each release |
| [`SECURITY.md`](https://github.com/Deluha/karazhan/blob/main/SECURITY.md) | How to report a vulnerability, and the supported versions |
| [`CODE_OF_CONDUCT.md`](https://github.com/Deluha/karazhan/blob/main/CODE_OF_CONDUCT.md) | How we treat each other |

## License

MIT, see [`LICENSE`](https://github.com/Deluha/karazhan/blob/main/LICENSE).
