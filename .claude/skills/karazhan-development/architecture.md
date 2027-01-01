# Architecture

Where code goes and what it is called. The systems and their codenames are defined in `ROADMAP.md`
(*Codenames*); this file maps them to the tree.

## Module map

| Path | What it holds | Since |
|---|---|---|
| `src/karazhan/__init__.py` | The facade: the public Python API, listed in `__all__` | Phase 1 |
| `src/karazhan/__main__.py` | `python -m karazhan`, which calls the Opera | Phase 1 |
| `src/karazhan/_cli.py` | The Opera: every command; parses, calls the engine, renders | Phase 1 |
| `src/karazhan/_errors.py` | The expected failures, typed: `KarazhanError` and its subclasses | Phase 3 |
| `src/karazhan/_tower.py` | The tower's place on disk: layout, discovery, configuration | Phase 3 |
| `src/karazhan/_moroes.py` | Moroes, the store: the only module that opens a connection or runs SQL; the migration runner, the write lock, the journal mode | Phase 3 |
| `src/karazhan/_migrations/` | The numbered, forward-only SQL migrations, shipped in the wheel | Phase 3 |
| `src/karazhan/_sources.py` | The Curator's sources: the `Source` protocol, the `SOURCES` registry, the directory and git sources | Phase 4 |
| `src/karazhan/_ignore.py` | The Curator's ignore rules: a gitignore-syntax matcher and the built-in exclusions, on the standard library | Phase 4 |
| `src/karazhan/_parsers/` | The Curator's parsers: the `PARSERS` registry, decoding, and one module per file type, each returning a title and blocks with line ranges | Phase 4 |
| `src/karazhan/_chunker.py` | The Curator's chunker: heading-aware passages with a size target and overlap, their content hash, and the chunker's fingerprint | Phase 4 |
| `src/karazhan/_curator.py` | The Curator's sync: reads each source, tells what changed by content hash and writes documents and passages through Moroes | Phase 4 |
| `src/karazhan/_maiden.py` | Maiden of Virtue: finds credentials in a document's text and replaces them before it is parsed; the ruleset's identity (`RULESET`) that the fingerprint and each document record | Phase 5 |
| `src/karazhan/_redaction/` | The vendored gitleaks ruleset (`gitleaks.toml`, unchanged, its hash pinned by a test) and its licence, shipped in the wheel | Phase 5 |
| `src/karazhan/_attumen.py` | Attumen, lexical search: the full-text index's tokenizer (`TOKENIZER`), query building from a person's words, and BM25 ranking with column weights; its SQL lives in Moroes | Phase 6 |
| `src/karazhan/_chess.py` | Chess Event, evaluation: the golden file, the `Retriever` protocol, the metrics, the report and the comparison of two reports | Phase 7 |
| `src/karazhan/_benchmarks.py` | Chess Event's self-contained sets: scoring one in a throwaway tower, and the `BENCHMARKS` registry of public sets with their pull | Phase 7 |
| `src/karazhan/_download.py` | The one module that opens a network connection: a download pinned by size and checksum, and the cache folder; called only by an explicit pull | Phase 7 |
| `src/karazhan/_embedders.py` | Shade of Aran's embedders: the `Embedder` protocol with an entry point each for queries and documents, the `EMBEDDERS` registry, the pinned models and their pull, the tokenizer, and the hashing embedder of the tests | Phase 8 |
| `src/karazhan/_aran.py` | Shade of Aran, vector search: the text a passage is embedded as (`TEMPLATE_VERSION`), embedding what has no vector, which embedder a tower uses, and exact cosine search; its SQL lives in Moroes | Phase 8 |
| `src/karazhan/_medivh.py` | Medivh, the query engine: the search modes, the fusion of the two rankings, the shaping of what a search returns, its budget and Markdown, and the result model `SearchResult` and `SearchResults`; reading a cited document (`DocumentText`) | Phase 9 |
| `src/karazhan/_rerankers.py` | Medivh's rerankers: the `Reranker` protocol and the `RERANKERS` registry; no model is bundled, `overlap` is for the tests | Phase 9 |
| `src/karazhan/_netherspite.py` | Netherspite, the MCP server: its tools, their result models, notes and size cap, and the one thread that owns the tower; imported only by `serve`, as it needs the `mcp` extra | Phase 10 |
| `src/karazhan/_*.py` | Engine modules, one per system or concern, private | Phase 3 on |
| `tests/` | Every test, and `conftest.py` with the offline guard | Phase 1 |
| `tests/evaluation/` | The bundled evaluation set (`set.json`, `questions.jsonl`, `corpus/`) and the committed baselines; not in the published package | Phase 7 |
| `tools/` | Development scripts: set-up, verify, the checkers, the agent hooks' logic | Phase 1 |
| `.claude/` | The guidance machinery for Claude Code: skill, agents, hooks, rules, settings | Phase 2 |
| `.github/` | CI workflows, templates, Dependabot, code owners | Phase 1 |

When a phase adds a module, it adds its row here in the same commit.

## Dependencies between modules

- The Opera and Netherspite depend on the engine; the engine never imports them.
- Only Moroes opens a SQLite connection. Every other system asks Moroes.
- Medivh composes Attumen and Shade of Aran; neither knows about the other.
- `tools/` and `tests/` may import the package; the package never imports them.

## Naming

- Codenames appear in the docs, in internal module names (`_moroes.py` is fine) and in banners on standard
  error. Never in a public identifier: command names, flags, configuration keys, names in `__all__`, MCP
  tool names and output fields use plain words (`search`, `sync`, `serve`).
- A new system takes a codename from the roadmap's table; a new codename is an ask-first item.
- Modules and functions are `snake_case`, classes `PascalCase`, constants `UPPER_SNAKE_CASE`. Private means
  a leading underscore; anything not in `__all__` is private whatever its name.
- Tests are named for the behaviour they pin: `test_a_second_sync_changes_nothing`, not `test_sync_2`.
