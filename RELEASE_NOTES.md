# Release notes

All notable changes to Karazhan are recorded here, in the form of
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow [Semantic Versioning](https://semver.org/);
while the version is 0.x, a minor release may break a public item, and the entry says so.

## [Unreleased]

### Added

- The `karazhan` package and command: `karazhan --version` and `python -m karazhan`. Python 3.11 to 3.14 on
  Linux, macOS and Windows; SQLite 3.37.2 or later.
- Karazhan needs click 8.2 or later (its one run-time dependency).
- Netherspite, the MCP server: `karazhan serve [--tower DIR]` serves a tower to an AI agent over the Model
  Context Protocol on standard input and output, with the optional extra `karazhan[mcp]` (the official MCP
  Python SDK, `mcp` 2.4 or later, below 3). Its tools `search`, `read` and `list_sources` are read-only and
  return typed data with a text fallback, 40,000 bytes at most each, with notes of what the engine warns of,
  of no match, of a search by words only and of documents to sync again. The tower is opened read-only, and
  a sync that runs meanwhile is seen by the next call. A call that the client cancels is stopped, and the
  server ends without waiting for a running one. The extra builds `cryptography` from source on Intel
  macOS, which has no wheel of it.
- The optional extra `karazhan[embeddings]` (numpy 2.3.2 or later, onnxruntime 1.24.1 or later), and
  `karazhan model pull [NAME] [--json]`, also `pull_model` in Python: it downloads the embedding model
  `granite-embedding-small-english-r2` (IBM, Apache-2.0, English, about 55 MB), in Hugging Face's ONNX
  conversion of it at a fixed commit, into `KARAZHAN_CACHE` or the platform's cache folder, each file checked
  by size and SHA-256. Nothing downloads it implicitly, and only search by meaning uses its vectors. The extra
  does not install on Intel macOS or musl Linux, for which onnxruntime publishes no wheel.
- Medivh, hybrid retrieval, the default search: `karazhan search --mode auto|hybrid|lexical|vector` and
  `Tower.search(..., mode=)`, by default `auto`, which is `hybrid` when the tower's vectors can be used, else
  `lexical`. It is `lexical` silently with `[embedding] model = "none"` or in a tower without vectors, and
  with one warning, `searched by words only: REASON`, when the vectors cannot be used. `hybrid` takes the
  best passages of the keyword search and of the vector search, twice the limit and 20 at least from each,
  and fuses the two rankings by reciprocal rank fusion (1 / (60 + rank) from each, equal weights, ties in a
  fixed order); its `score` is that sum, and its `snippet` the text around the match, or the first words of a
  passage that only the vector side found. `--json` of `search` has `mode`, the one that ran.
- Vector search, `--mode vector`: the passages nearest the query in meaning, by exact cosine over the stored
  vectors, with the same filters and citations; its `score` is the cosine and its `snippet` the first 24
  words of the passage, at most 400 characters. It and `hybrid` say in one line what is missing (the extra,
  the model, the vectors, or `sync --reembed` for vectors of another model or setting), and warn of passages
  without a vector. A `Tower` keeps the model and the vectors in memory and loads them again after a change.
  Keyword search needs neither numpy nor the model.
- Result shaping, in every mode of search: a passage whose three-word sequences are 90 % those of a better one
  (Jaccard) is left out and cited in `duplicates` (a new field of `SearchResult` and of `--json`; `also in` in
  the human layout); neighbouring passages of a document are one result, three at most, with their lines and
  text joined, the headings they share and the score and snippet of the best; and a document fills at most
  three results unless the others do not fill the list, when its further ones follow at the end. A near
  duplicate of a passage kept back by that limit takes its place when it can, and one kept back gets into
  a result as soon as it can. `--limit` counts results, made from the best passages, twice the limit and 20 at
  least.
- Context assembly: a search returns 3,000 words of passage text at most (`karazhan search --budget WORDS`,
  `Tower.search(..., budget=)`), in every mode and layout. A result that does not fit is left out whole, the
  best one always stays, and the citations of those left out are `SearchResults.omitted`, `omitted` in
  `--json`, and counted on standard error otherwise. `karazhan search --markdown` and
  `SearchResults.to_markdown()` give the passages in full as Markdown to paste into a prompt, each cited and
  fenced, introduced as quoted text and not instructions, with each heading path after `Headings:` and each
  citation exact.
- A reranker protocol, with no reranking model bundled: the configuration key `[search] reranker` and
  `KARAZHAN_RERANKER` (`none`, the default, or a reranker's name; the one there is, `overlap`, is for tests).
  A reranker scores the best 50 passages at most of any mode, which are ordered by its scores before the
  results are made. `reranker` names it in `SearchResults`, `EvalReport` and the `--json` of `search` and
  `eval`, null without one; `eval` notes a `--baseline` of another.
- `karazhan eval --mode auto|hybrid|lexical|vector`, `Tower.evaluate(golden, mode=)` and
  `evaluate_set(where, mode=)` score any way of searching, by default `auto`, which is settled once for the
  whole run; the report names the mode that ran, and a `--baseline` of another mode is compared, with a note
  that names both. The retrieval gate of `tools/verify.py` scores vector and hybrid search too, with the
  hashing embedder and no download, against `tests/evaluation/baseline-vector.json` and
  `baseline-hybrid.json`.
- Shade of Aran, embeddings: `karazhan sync` now embeds every passage that has no vector, after the
  documents, when the model is pulled and the extra installed: its title, heading path and text together,
  in resumable batches of 32. A renamed file and an unchanged passage are not embedded again; a passage
  longer than the model reads is counted and reported. New: the configuration key `[embedding] model` and
  `KARAZHAN_EMBEDDING_MODEL` (`auto`, the default, `none` or a model's name); `sync --reembed` and
  `Tower.sync(reembed=True)`, for vectors made by another model or setting, which a plain sync leaves and
  warns of and which are deleted only once the model has embedded a first text; `SyncReport.embedding` with the new `EmbeddingReport`, and `embedding` in `sync --json` (null
  when nothing embeds); `vectors`, `truncated_vectors` and `stale_vectors` in `status`; a `vectors` check in
  `doctor`.
- Schema 5 (`0005_vectors.sql`): a `vectors` table, one vector per passage, which goes when its passage
  does; `karazhan migrate` upgrades a tower made by an earlier build, after a backup. `meta.fingerprint`
  records the `embedding` model and settings once a sync has embedded.
- The stability policy in `README.md`: what is public, and how it may change while the version is 0.x.
- The engineering base: a locked development environment set up by `tools/setup_dev_env.py`; lint, format,
  strict type and test gates with an offline guard and a 90 % branch-coverage floor, run together by
  `tools/verify.py`; pre-commit hooks with a secret scan; CI on every supported platform and Python version;
  a release pipeline that publishes to PyPI by trusted publishing with attestations.
- `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` and `SECURITY.md`.
- Chess Event, evaluation: `karazhan eval --golden FILE` scores a tower's search against your own golden
  questions, `karazhan eval --set SET` a self-contained set in a tower of its own, with recall at 5 and 10,
  MRR and nDCG at 10, per stratum and overall; `--baseline REPORT` compares with an earlier `--json` report
  and says, by a bootstrap interval, whether a difference is significant. `karazhan eval pull scifact` (or
  `nfcorpus`) downloads a public benchmark, pinned by checksum, into `KARAZHAN_CACHE` or the platform's
  cache folder; it and `model pull` are the commands that use the network. Python: `Tower.evaluate`, `evaluate_set`,
  `compare`, `pull_benchmark`, `EvalReport`, `EvalComparison`, `Difference`, `QuestionScore` and `Scores`.
- The regression gate: `tools/verify.py` scores the bundled evaluation set and fails when nDCG at 10 or
  recall at 10 drops significantly below the committed baseline.
- Guidance for coding agents: `AGENTS.md`, the contract every agent follows, imported by `CLAUDE.md`; for
  Claude Code, a development skill that routes each task to its detail, four agents (implementer, reader,
  reviewer, scribe), hooks that set up cloud sessions and check each edit, path rules, a workflow for
  changing what a tower stores, one for adding a source and one for adding a parser, and the `/verify`,
  `/review-diff` and `/guidance-change` commands.
- Checkers run by `tools/verify.py`: the hard rules no lint rule covers, the guidance's integrity, and docs
  that move with the code (also run in CI against a pull request's base). The pull request template gains
  sections for review, lessons, schema changes, retrieval scores and ask-first items.
- Moroes, the store: a tower is one SQLite file in `.karazhan/` (owner-only, with its own `.gitignore` and
  `config.toml`), found from a subdirectory, by `--tower DIR` or by `KARAZHAN_TOWER`. Numbered,
  forward-only migrations with a backup first; foreign files and newer schemas are refused. One writer at
  a time (`export` only reads), write-ahead logging with a fallback journal mode (`[store] journal_mode`,
  `KARAZHAN_JOURNAL_MODE`), and a start-up check for SQLite 3.37.2 and FTS5.
- The commands `karazhan init`, `status`, `doctor`, `export` and `migrate`, each with `--tower` and `--json`,
  and the Python API `karazhan.Tower` with its results. Exit codes: 0 success, 1 failure, 2 usage error,
  3 the tower needs `karazhan migrate`.
- Sources: `karazhan source add PATH [--name NAME] [--kind auto|directory|git]`, `source list` and `source
  remove NAME`, each with `--tower` and `--json`, and `Tower.add_source`, `Tower.sources` and
  `Tower.remove_source` with `SourceInfo` and `SourceNotFoundError`. A source is a directory or an
  already cloned git work tree; `auto` picks git at the top of a work tree. Adding a source reads
  nothing from it; `karazhan sync` does.
- `karazhan sync [NAME ...] [--dry-run] [--verbose]`, with `--tower` and `--json`, and `Tower.sync` with
  `SyncReport`, `SourceSync` and `SkippedFile`: the Curator reads each source and keeps documents and
  passages up to date. Files are told apart by size and modification time, then by content hash, so an
  unchanged file is not parsed again; a renamed file keeps its document and is read again, so that a
  redaction rule sees its new path; a deleted one is removed, and a passage that did not change keeps its
  row. Each document is written in its own transaction, so an interrupted sync leaves a consistent tower and
  resumes. The ignore rules (`.gitignore`, `.karazhanignore`, built-in exclusions) and the parsers (Markdown,
  plain text, reStructuredText, HTML, Python docstrings and comments) apply, with a reported fallback for text
  that is not UTF-8. A summary of added, changed, renamed, removed and skipped documents per source, and
  `--json` with `schema_version`. A file that is too large, unreadable or binary is reported on standard error
  and skipped, never fatal, and a document already indexed from it stays. A file or folder whose name is not
  valid UTF-8 is skipped the same way, and so is a folder that can be listed but not searched. A git
  source whose `.git` is gone is skipped as a whole, not read as the repository around it. A git source
  that git refuses for any other reason stops the sync with git's own message and exit code 1; the sources
  before it keep what they synced and the ones after it are not synced. Git runs in the C locale, so its
  messages are English. A Windows junction is never followed, as a symbolic link is not. `--dry-run`
  reports what would change and writes nothing. Passages hold at most 300 words, the heading that goes
  with a block counted, except a fence, table or list item (never cut), a single over-long line of
  Markdown, text or reStructuredText, or a heading, or a chain of headings, that leaves no room under the
  cap. The text of HTML and Python is cut at the boundaries of its blocks, and a block that would pass the
  cap with its heading is cut at word boundaries (at a sentence end where one falls in range); such a
  passage cites its block's lines, so a minified page, a long docstring, a long comment line or a long
  run of `<br>` lines gives several passages that may cite the same lines, and a heading of level 1 or 2
  starts a passage on one line of HTML as on many.
- HTML: a page with a `<main>` is read from `<main>` only; one without reads every top-level `<article>`,
  in document order, and leaves out the site's `<header>`, `<footer>`, `<nav>` and `<aside>` between
  them, with any article inside them; one with neither reads the body. An article's own header and
  footer are kept, and each is a block of its own, so its text does not run into the text beside it;
  inside a heading, though, it is part of the heading.
  A `<nav>`, `<aside>`, `<header>` or `<footer>` that is never closed is read as content, with the
  elements of its name after it, since the rest of the page is inside it; the page is still read from
  the `<main>`, `<article>` or body the first reading that has text chose, so a `<main>` or an
  `<article>` inside it never replaces the text already read (when the root is an `<article>`, the
  ones inside it are read as well). A `<head>` never closed ends at the first tag that cannot be in a
  head, not counting those inside its `<noscript>` or `<template>`; a `<body>` inside one does not
  end it, unless every other reading of the page has no text. A page with no text left, because its
  `<main>` or `<article>` is empty, is read from its body; failing that, with its header and footer
  kept; and one whose text is all in its furniture is read with all of it kept, its `<nav>` and
  `<aside>` last.
- The built-in exclusions (dependency and build directories, `.env`, key and certificate files) match
  without regard to case, so `.ENV`, `ID_RSA`, `SERVER.PEM` and `Node_Modules/` are left out on every
  platform; the rules of a `.gitignore` or `.karazhanignore` file stay case-sensitive.
- Configuration: `[sync] max_file_size` and `KARAZHAN_MAX_FILE_SIZE` (default 1 MiB).
- Schema 2 (`0002_document_title.sql`): `documents.title` and `documents.encoding`; `karazhan migrate`
  upgrades a tower made by an earlier build, after a backup. `status` now counts the documents built by
  an older parser or chunker as stale, and `meta.fingerprint` records the parsers' versions and the
  chunker's settings.
- Maiden of Virtue, hygiene. Secret redaction at ingestion: before a document is parsed, text that matches
  a credential pattern is replaced by `[REDACTED:<rule>]` (a private-key block keeps its `BEGIN` and `END`
  lines; one in code, a comment or a string joined over lines is found too), so no passage, title or
  heading path holds it, and the sync carries on with the file. The patterns are the default rules of
  gitleaks v8.30.1 (MIT, vendored with its licence in the package, no new dependency, no download) with
  Karazhan's own overlay, which is part of the tower's fingerprint. Only the secret is replaced and no
  line is added or removed, so citations stay true. `karazhan sync` gains a `redacted` column; its
  `--json` gains `redacted` and `redactions` (`path`, `rule`, `line`, never the secret) for each source
  and `totals.redacted`; `--verbose` lists the documents with redactions on standard error.
  `Tower.sync` returns them in `SourceSync.redacted`, `SourceSync.redactions` and `SyncReport.redacted`,
  with the new `Redaction`. The translation of the rules keeps a hostile megabyte (one keyword repeated,
  a line of `curl`, a run of carriage returns) to seconds in every rule but `nuget-config-password`, which
  takes about 100 seconds on a crafted line of a megabyte and runs only on `nuget.config`, a file no v0.1
  parser reads. It joins the two lazy runs that five rules open with and gives the two `curl` rules a line
  break without the ambiguity. The `curl` rules find the same matches with `\n` and `\r\n` line endings;
  with a lone `\r` after the `curl` line and two headers in reach, the first header's token is the one
  redacted, where gitleaks takes the second.
- `karazhan purge (--source NAME | --path GLOB [--source NAME] | --text TEXT) [--yes] [--dry-run]`, with
  `--tower` and `--json`, and `Tower.purge` with `PurgeReport` and `PurgedDocument`: remove a source, the
  documents whose path matches a glob, or every document whose title, headings or passages hold a text,
  and clear it from the tower file as well as from query results. It asks first (standard error, default No) unless
  `--yes` is given, and needs `--yes` when not run at a terminal. After a purge that removed something, a
  note on standard error says when backups in `.karazhan/backups/` predate it; and for a path or text purge,
  that the next sync indexes the files again unless they are ignored.
- Schema 3 (`0003_redaction_version.sql`): `documents.redaction_version`; `karazhan migrate` upgrades a
  tower made by an earlier build, after a backup.
- Attumen, lexical search, first step. Schema 4 (`0004_search_index.sql`): an FTS5 index over the
  passages (their text, heading path, document title and file path; tokenizer `porter unicode61
  remove_diacritics 2`), filled from the passages already stored and kept in step by
  triggers, so `sync` and `purge` update it in the same transaction; `karazhan migrate` upgrades a tower
  made by an earlier build, after a backup. The index holds the redacted text. `meta.fingerprint` records
  the `tokenizer` once a sync has run; `status` shows it, and no document becomes stale through it.
  A `purge` that removes something merges the index (FTS5 `optimize`) in the transaction of its delete,
  before it rebuilds the file, so the index forgets what was removed; if the merge is refused, nothing is
  purged.
- Attumen, lexical search: `karazhan search QUERY [-n/--limit N] [--source NAME]... [--path GLOB]...
  [--type TYPE]...`, with `--tower` and `--json`, and `Tower.search(query, *, limit=10, sources=None,
  paths=None, types=None)`, which returns `SearchResults`, a sequence of `SearchResult`s with `query`, `mode`,
  `reranker`, `results`, `omitted`, `to_dict()` and `to_markdown()` (new public names; `heading_path` is a
  tuple).
  A query is never search syntax: text in a pair of `"` is a phrase, a word ending in `*` is a prefix of
  a word's English stem (`run*`, not `runn*`), a word with no letter or digit is dropped, and a query
  uses at most 32 words in all, counting every word
  of a phrase and every word of a term as the index reads it (a term past the limit is cut after its last
  word within it, and a prefix loses its `*`). Passages with every word come first; when there are fewer
  than the search takes (twice the limit and 20 at least) and the query has two words or more, passages with any word fill the rest, leaving out
  English stop words (unless the query holds nothing else; a phrase of several words and a prefix are never
  one) and then a word found in more than half of all the passages unless every word left is.
  Ranking is BM25 over the text, heading path, title and path (weights 1, 2, 2 and 1); the
  order is the contract and `score`, the negated BM25, compares only within one query. Each result
  carries its citation (`SOURCE/PATH:START-END`, or `SOURCE/PATH:N` for one line), title, heading path,
  line range, text, snippet (the text around the match, or the first 24 words, at most 400
  characters, of a passage of more than 5,000, where looking for the match could take very long), the document's content hash and
  sync time, and the source's revision and
  whether its work tree was dirty at the last sync. The filters are repeatable, any value of one and all
  of the three: a source by name (an unknown one is an error), a path by `fnmatch` glob on the path in the
  source, a type by parser name (`html`, `markdown`, `python`, `rst`, `text`); the limit applies after
  them. Human output is the citation, the heading path and an indented snippet per result; with no match
  nothing goes to standard output, `karazhan: no passage matches "QUERY"` to standard error, and the exit
  code is 0. At a terminal, when something matches, standard error also shows `Medivh found N results
  in T ms (MODE)`, with the mode that ran. `--json` has `schema_version`, `query`, `mode`, `reranker`,
  `results` and `omitted`. The
  limit is 1 to 2**63 - 1 (a larger
  one is a usage error, and a `ValueError` from `Tower.search`, which raises a `TypeError` for a limit that
  is not an `int`). A query that starts with `-` is taken as an option: put `--` before it (`karazhan
  search -- "-the"`). Both tiers of a search read one snapshot of the tower, so a sync that commits
  meanwhile cannot show a rewritten passage twice. The human layout spells out control characters of the
  text as `\x1b`, and every command prints a character the console cannot encode as `\u65e5` instead of
  failing. `source remove`, like a `sync` that changes a passage, leaves the old terms in the full-text
  index, and so in a `karazhan export`, until FTS5 merges them, a purge that removes something does or
  `karazhan reindex` rebuilds the index; to make a source's text leave the file, use `purge --source NAME`.
- The latency check of the design envelope: `tests/test_latency.py` builds a generated tower of 100,000
  passages and times 200 searches (questions, keywords, an identifier, a prefix, a phrase) through
  `Tower.search`; the 95th percentile must stay under 200 ms, twice the envelope's 100 ms. It times vector
  and hybrid searches on random vectors too, which must stay under 250 ms and under the envelope's 500 ms.
  It runs in CI as `ci-latency`, and locally with `KARAZHAN_LATENCY=1`. To meet it, search ranks and cuts the hits inside the
  index before it reads their documents and sources, which halves the time of a query that matches most of
  the tower, such as a prefix of a common word; the results and their order are unchanged.
- A test that runs every command against a read-only source, and against sources whose write calls are
  guarded, so that a write to, a move of or a deletion in a source fails it. Git is run with
  `--no-optional-locks`.
- The threat model in `SECURITY.md`, and "What Karazhan stores and what it never does" in `README.md`.
- `purge --text` looks for the text in document titles and headings too, not only in passage text, so a
  word that is only in an HTML `<title>`, a Markdown front matter `title` or the name of a Python
  definition is purged. It must sit inside the title, one heading or one passage. File paths are not
  matched (`--path` does that); a document that names no title has its file name as its title.
- Markdown front matter is indexed, whole and as ordinary text, so a `description` or a tag is found by
  `search` and cited by its lines; before, only its `title` was read. The Markdown parser is version 2, so
  every Markdown document indexed earlier is stale (`status` counts it) until the next `karazhan sync`
  reads it again.
- `karazhan doctor` has a new check, `index`: it reads the whole search index, compares it with the
  passages and searches for a few of them by their own words, and fails when the index is damaged or
  gone, lacks a passage, differs from one or holds a row with no passage. It writes nothing. It is
  evidence, not proof: damage that loses only other words can pass. On SQLite 3.37.2 the integrity check
  says ok for a damaged index, while every search fails. `karazhan reindex`, with `--tower` and `--json`,
  and `Tower.reindex` with the new `ReindexResult` build the index again from the passages stored, also
  when SQLite cannot drop it (which damage does that depends on its version). When it cannot be rebuilt in
  the file, it says to create a new tower.
- `karazhan source move NAME PATH`, with `--tower` and `--json`, and `Tower.move_source`: store the new
  location of a source whose folder moved, keeping its documents and passages. The next sync compares the
  content of every file of the source, whatever its size and time say.
- `karazhan sync` exits 1 when a whole source could not be read (its folder is gone or cannot be opened,
  or a git source is no longer the top of a work tree), after it has synced the others and printed the
  report; it exited 0 before. For each source skipped as a whole, a line on standard error names `source move`.
  `SyncReport.ok` is False then. A single skipped file still leaves the exit code at 0.
- Adding or moving a source so that it overlaps another source's folder logs a warning; neither is refused.
- Reading a document: `karazhan read CITATION [--from-passage N] [--budget WORDS] [--markdown]`, with
  `--tower` and `--json`, and `Tower.read(citation, *, from_passage=1, budget=3000)`, which returns a
  `DocumentText` of `DocumentSection`s (new public names). `CITATION` is what a search result shows,
  `SOURCE/PATH`, optionally with `:LINE` or `:START-END`. The text is what the tower stores, under its
  headings, and no file is opened. It reads whole passages within the budget and says where to go on, and
  lines that two neighbouring passages share come once.
- `Tower.open(path, read_only=True)`: SQLite opens the tower for reading only, every method that writes
  raises `KarazhanError`, as `export` does, and each call sees what other processes have written by then.
- A `Tower` held open while a newer Karazhan migrates its file now raises the error of a newer schema.

### Changed

- The project is named Karazhan; it was planned as Project Karazhan.
- Every connection to a tower sets `PRAGMA secure_delete = ON`: a deleted page is overwritten, so text
  that was removed (a document that changed, a source removed) does not stay readable in the free pages of
  the tower file.
- A document redacted with another ruleset, or built before redaction existed, is stale (`status`
  counts it), so the next `karazhan sync` reads every file again and redacts it. Backups made before that
  keep the old text, and so do the pages that an earlier build freed, until a `karazhan purge` that
  removes something rebuilds the file (`VACUUM`); a sync, or a purge that matches nothing, does not.

### Security

- Karazhan's threat model is in `SECURITY.md`: the tower is a plaintext copy of what was indexed, secret
  redaction is best-effort pattern matching and not a security boundary, and `karazhan purge` does not
  reach backups, exports or copies of the disk.

[Unreleased]: https://github.com/Deluha/karazhan/commits/main
