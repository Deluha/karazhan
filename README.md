# Karazhan

A local-first knowledge library: it indexes the documents you already have into one SQLite file and answers
questions with ranked, cited passages, from a command line, a Python API and an MCP server, so that AI coding
agents can consult your library instead of guessing.

**Status: pre-alpha.** The engineering base is in place; the store, ingestion and search arrive phase by
phase as planned in [`ROADMAP.md`](https://github.com/Deluha/karazhan/blob/main/ROADMAP.md). Today the
only command is `karazhan --version`.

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
karazhan --version
```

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
