# Release notes

All notable changes to Karazhan are recorded here, in the form of
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow [Semantic Versioning](https://semver.org/);
while the version is 0.x, a minor release may break a public item, and the entry says so. A version is released once its
tag is on GitHub, and the tag has its date; a pre-release (`0.1.0a1`) has no entry of its own.

## [Unreleased]

## [0.1.0]

Karazhan 0.1.0 is the first release: a local-first knowledge library. It reads folders and git work trees on your
machine into one SQLite file (a *tower*) and answers a question with ranked passages, each with its citation, through a
command line, a Python API and an MCP server. It writes no answer of its own and calls no language model. It is alpha:
a later 0.x release may break a public item. [`README.md`](README.md) specifies all of what follows.

A tower made by a build of `main` before this release is upgraded by `karazhan migrate`, after a backup.

### Added

**The store**

- The `karazhan` command, run as `karazhan` or `python -m karazhan`; `karazhan --version` names the version.
- A tower is `.karazhan/` in the directory where `karazhan init` ran (owner-only where the system allows it, and ignored
  by git), found from a subdirectory too, or named by `--tower DIR` or `KARAZHAN_TOWER`. A command takes `--tower` and
  `--json` wherever it has a tower or data to show.
- `status`, `doctor` (integrity, orphan rows, search index, vectors and location checks), `reindex`, `export` (one
  self-contained copy, never over an existing file) and `migrate`. Migrations are numbered and forward-only, and back
  the tower up first; a foreign file and a newer schema are refused.
- One writer at a time, and a journal mode that falls back on network drives. Configuration in `.karazhan/config.toml`
  or the environment (*Configuration* in the README). Exit codes: 0 success, 1 failure, 2 usage error, 3 the tower
  needs `karazhan migrate`.

**Sources and sync**

- `source add`, `list`, `move` and `remove`: a directory, or the tracked files of an already cloned git work tree.
- `sync` reads Markdown (front matter included), plain text, reStructuredText, HTML (the main content) and the
  docstrings and comments of Python files. It cuts them into passages along their headings, each with its line range.
- Only what changed is read and parsed again; a renamed file keeps its document. Each document has its own
  transaction, so an interrupted sync carries on. `--dry-run` writes nothing.
- `.gitignore` and `.karazhanignore` are honoured; dependency and build directories, `.env`, key and certificate files
  are never indexed. A file that is too large, unreadable or binary is skipped and reported; a source that cannot be
  read as a whole makes the exit code 1.

**Hygiene**

- Secrets are redacted before a document is parsed, with the rules of gitleaks v8.30.1 (vendored with its licence) and
  Karazhan's own overlay. Only the secret is replaced and no line is added or removed, so citations stay true.
- `purge` removes a source, the documents matching a path glob or those holding a text, and clears it from the tower
  file, not only from the results. It asks first, unless `--yes` is given.
- A source is only ever read: nothing in it is written, moved or deleted.

**Search**

- `search QUERY` returns passages with their citation (`SOURCE/PATH:START-END`), heading path, snippet and version.
  Filters by `--source`, `--path` and `--type`, and `--limit`. A query is never search syntax, but for `"phrases"` and
  `prefix*`, and uses at most 32 words.
- `--mode auto|hybrid|lexical|vector`. Lexical search is BM25 over FTS5; vector search is exact cosine over the stored
  vectors; hybrid fuses the two by reciprocal rank fusion. `auto`, the default, is hybrid when the tower's vectors can
  be used, else lexical.
- Results are shaped: near duplicates are shown once, neighbouring passages are merged, and a document fills at most
  three results unless the others do not fill the list. A budget of 3,000 words (`--budget`) bounds the text, though the
  best result always stays. `--markdown` gives the results ready for a prompt.
- A reranker protocol, off by default (`[search] reranker`); no reranking model is bundled.

**Embeddings** (the optional extra `karazhan[embeddings]`)

- `model pull` downloads `granite-embedding-small-english-r2` (IBM, Apache-2.0, English, about 55 MB) at a pinned
  revision, checked by size and SHA-256. `sync` then embeds the passages that have no vector, in resumable batches.
- `sync --reembed` replaces the vectors after a change of the model or of its settings.
- The extra does not install where onnxruntime has no wheel: Intel macOS, musl Linux and, for now, Python 3.15.

**Reading**

- `read CITATION` returns the stored text a citation names, section by section, and says where to go on. It opens no
  file.

**MCP server** (the optional extra `karazhan[mcp]`)

- `serve` gives an agent the tools `search`, `read` and `list_sources` over standard input and output. It is read-only,
  sees later syncs, marks passages as quoted text and keeps each result to 40,000 bytes.
- On Intel macOS the extra builds `cryptography`, a dependency of the MCP SDK, from source.

**Evaluation**

- `eval --golden FILE` scores your tower on your own questions, `eval --set SET` a self-contained set: recall at 5 and
  10, MRR and nDCG at 10. `--baseline REPORT` says whether a difference is significant.
- `eval pull scifact` or `nfcorpus` downloads a public benchmark, pinned by size and checksum.

**Python API and stability**

- `karazhan.Tower` does what the commands on a tower do (`serve` aside), and `Tower.open(read_only=True)` refuses
  every write.
  `evaluate_set`, `compare`, `pull_benchmark` and `pull_model` need no tower.
- The stability policy (*Stability* in the README) says what is public and how it may change while the version is 0.x.

**Project**

- Python 3.11 to 3.14 on Linux, macOS and Windows, SQLite 3.37.2 or later with FTS5. The core depends on `click` 8.2 or
  later alone. MIT license; [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) lists what others wrote.
- For contributors: one verify command with a retrieval regression gate on a bundled evaluation set, CI on every
  supported platform, publishing to PyPI by trusted publishing with attestations, and the guidance for coding agents
  (`AGENTS.md`).

### Security

- Offline by default: only `model pull` and `eval pull` (`pull_model` and `pull_benchmark` in Python) use the network,
  and onnxruntime's telemetry is turned off before Karazhan imports it.
- [`SECURITY.md`](SECURITY.md) holds the threat model: the tower is a plaintext copy of what was indexed, redaction is
  best-effort pattern matching and not a security boundary, `purge` does not reach backups, exports or copies of the
  disk, and an indexed passage can carry instructions aimed at an agent that reads it.
- Deleted pages of a tower are overwritten (`secure_delete`), so removed text does not linger in its free pages.

[Unreleased]: https://github.com/Deluha/karazhan/compare/v0.1.0...main
[0.1.0]: https://github.com/Deluha/karazhan/tree/v0.1.0
