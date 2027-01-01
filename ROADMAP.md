# Karazhan — Roadmap

What is planned, and the decisions that bind what is built. `RELEASE_NOTES.md` records what shipped. A release's
phases leave this file with the release; the decisions that still bind stay, by system. Every decision says who took
it and when; an item marked *confirmed* is a default the owner accepted on that date.

The full text of the eleven phases of v0.1, with each sign-off and review decision, is in the history:
`git show 0675b2b:ROADMAP.md` (Phase 11's own is under *Release v0.1.0* below).

## What Karazhan is

A local-first knowledge library, open source under the MIT license. It ingests the documents a person or a
team already has (Markdown, text, HTML, reStructuredText, Python docstrings, in local folders and git
repositories), indexes them into one SQLite file, and returns ranked, cited passages. It is reachable three
ways on one engine: a command line, a Python API, and an MCP server, so that AI coding agents can consult the
library instead of guessing.

What sets it apart from the retrieval projects that already exist:

- **One file, no services.** A library is a single SQLite database (a *tower*). No server, no vector
  database, no account. `karazhan export` writes one self-contained file that moves the library.
- **Offline by default.** Indexing and search make no network call. Nothing leaves the machine, and
  nothing is fetched, unless a benchmark or the embedding model is pulled explicitly.
- **Every result is cited.** A passage always carries its document, heading path, line range and the version
  of the content it was read from, so a person or an agent can check it at the source.
- **Retrieval quality is measured, not asserted.** A built-in evaluation harness scores retrieval against
  golden questions. CI fails a change that makes the offline scores significantly worse, and a retrieval
  change states its scores with the real embedding model before it merges.

## Name and homage

The project is **Karazhan**; its repository is `Deluha/karazhan`, and its package and command are `karazhan`
(owner, 2026-12-09, replacing the name *Project Karazhan* and the repository name `project-karazhan` decided
on 2026-11-25; the name `karazhan` was unregistered on PyPI on 2026-11-25, and a name is only held once a real
release is published under it).

The notice below stands in `README.md` and is carried by every release (owner, 2026-11-25; the project's
name in it updated by the owner on 2026-12-09):

> Karazhan is an independent open source project, named after the legendary raid as an homage. It is
> not affiliated with or endorsed by Blizzard Entertainment, and it has nothing to do with World of Warcraft.

The project uses no Blizzard artwork, logo, font or text.

## Codenames

Each system is named after a figure or encounter of Karazhan, the tower of the Guardian Medivh. A *tower* is
one library: one SQLite file plus its configuration.

| Codename | System | Why the name |
|---|---|---|
| **Medivh** | The lead feature: the query engine. It builds the query, runs the lexical and vector searches, fuses and shapes their results, and returns cited passages | The Guardian, master of the tower: every question goes to him |
| **The Curator** | Ingestion: sources, parsers, chunking, ignore rules, change detection, incremental sync | The construct that keeps the tower's collection |
| **Moroes** | The store: the SQLite schema, migrations, configuration and housekeeping. The only code that writes to a tower | The tower's steward |
| **Attumen** | Lexical search: the full-text index and BM25 ranking | The Huntsman: he tracks exact terms |
| **Shade of Aran** | Embeddings and vector search | The shade in the Guardian's Library: each passage's vector is its shade |
| **Chess Event** | Evaluation: golden question sets, retrieval metrics, the regression gate | A game with fixed rules and a scored outcome |
| **Maiden of Virtue** | Hygiene: secret redaction at ingestion, purge, the read-only guarantee towards sources | She purges what must not be kept |
| **Netherspite** | The MCP server: the portal through which agents reach the tower | The dragon of the portals |
| **Opera** | The command line: every command and how its output is rendered | The stage on which the others perform |

Where a codename appears (*confirmed 2026-11-25*): in the docs, in internal module names, and in a banner that an
interactive command prints to stderr. Never in a public identifier: command names, flags, configuration
keys, the Python API, MCP tool names and output fields use plain words (`search`, `sync`, `serve`), so that
scripts and agents never depend on a codename.

Reserved for later releases (see *Not in v0.1*): **Nightbane** (answer synthesis by a language model,
summoned on demand), **Terestian Illhoof** (the web crawler and its fetchers), **Prince Malchezaar**
(a shared, multi-user server with access control), **Netherspite's HTTP portal**, **the Opera's second act**
(a web interface).

## Scope rules

Set 2026-11-25; the owner delegated the scope to the planning session.
Goal: a person points Karazhan at folders and repositories, and they or their AI agent get the right passage, with its
citation, in well under a second, entirely on their own machine. Constraint: every CPython version from 3.11 that is
not end-of-life (3.15: see *Engineering and agent guidance*), one SQLite file per tower, no service to run.

- **Local and offline.** No network call at import, index, search or test time. A component that needs the network (a
  model download, a public evaluation set) runs only on an explicit command, and what it downloads is pinned to a
  revision and verified by checksum.
- **Retrieval only.** v0.1 returns ranked, cited passages. It generates no text and calls no language model.
- **Every result is cited.** No surface returns a passage without its citation. Retrieved text is data: no component
  executes it or follows instructions found in it, and no surface serves text that was not stored in the tower.
- **Read-only towards sources.** Karazhan never writes to, moves or deletes a source file or repository.
- **One engine, every surface.** A retrieval capability is implemented once and exposed by the Python API, the command
  line and the MCP server in the same pull request.
- **Measured retrieval.** A change to query building, ranking, chunking or embedding states its Chess Event scores
  before and after in the pull request. A significant drop needs the owner's sign-off. A default is tuned on the
  bundled set only with held-out evidence that it generalises.
- **Reproducible index.** A tower records what built it (parser, chunker, tokenizer, redaction ruleset, embedding
  model revision and settings). A change to one of them marks stale only what it invalidates.
- **Few dependencies.** The core installs with the standard library plus the few packages a phase's sign-off confirms.
  Embeddings and the MCP server are optional extras.
- **Stable contracts.** What is public is written down (*Stability policy*) and changes only with a release-notes
  entry. Machine-readable output carries a schema version. A newer Karazhan always opens an older tower.
- **Delivery.** One pull request per phase, several commits each. Database schema changes ship as numbered,
  forward-only migrations that are never edited once merged.
- **Sign-off.** Each phase lists what the owner confirms before its code is written.
- **Naming.** New systems take a Karazhan codename from the table above; a new codename is an owner decision.

### Design envelope

The owner, 2026-11-25; the targets "set in Phase 8" were decided under the delegation (2026-12-31). Reference hardware
(owner, 2026-12-16): the GitHub-hosted `ubuntu-24.04` standard runner (4 vCPU, 16 GB, SSD) on Python 3.11. CI checks
the search times on a generated tower for every change.

| Measure | Target |
|---|---|
| Tower size | up to 100,000 passages (roughly 10,000 documents) on a laptop |
| Lexical search, 95th percentile, warm process | under 100 ms at the size above |
| Hybrid search, 95th percentile, warm process (Python API, MCP server) | under 500 ms at the size above, exact vector search, no approximate index |
| One-shot command (`karazhan search`, cold start) | under 2 s at the size above; it pays interpreter start, model load and vector load (set in Phase 8) |
| Indexing throughput with embeddings | at least 15 passages a second; embedding is resumable after an interruption (set in Phase 8) |
| Re-sync of an unchanged source | no document re-parsed, no passage re-embedded; a renamed file and an unchanged passage of an edited file are not re-embedded either |
| Platforms | Linux, macOS and Windows, tested in CI from Phase 1 |

### Stability policy

What is public, and what a 0.x release may change, is in `README.md`, *Stability* (*confirmed 2026-11-25*; owner,
2026-12-09).

## Decisions that bind

What a later change could undo by mistake or measure again. `README.md` specifies what a user sees.

Unless an item says otherwise, the owner decided *Engineering* on 2026-12-09 and its agent guidance on 2026-12-11,
*Moroes* and *The Curator* on 2026-12-16, *Maiden of Virtue* on 2026-12-16 and 2026-12-17, and *Attumen* on
2026-12-17; *Chess Event*, *Shade of Aran* and *Medivh* were decided under the delegation (see *Running a phase*) on
2026-12-31, and *Netherspite* on 2027-01-01.

### Engineering and agent guidance

- **Platforms and tools.** Python 3.11 to 3.14 on Linux, macOS and Windows; 3.15 joins once it is final
  (owner, 2026-12-09). It is final, and is not in CI yet, as `onnxruntime` has no wheel for it (1.32.0, 2027-01-01) and
  the test environment needs it; on 3.15.2 every test that does not need it passed. For the owner to confirm (see
  *Release v0.1.0*). The minimum SQLite is 3.37.2, that of Ubuntu 22.04, tested in CI. `hatchling` builds;
  `mypy --strict` and 90 % coverage gate.
- **Dependencies.** The core needs `click` alone (*confirmed 2026-11-25*), `click>=8.2` (owner, 2026-12-16). A change
  that calls a dependency API for the first time first runs the suite at the lowest versions (owner, 2026-12-17).
- **O1, the homage** (owner, 2026-11-25). The owner's wording is kept, though "nothing to do with" a game whose raid
  it is named after can read as contradictory. The owner checks the trademark registers before the first release; this
  file is not legal advice.
- **O2, the contract** (owner, 2026-11-25). `AGENTS.md` is the tool-neutral contract for every coding agent;
  `CLAUDE.md` imports it and adds the Claude-only parts. At most 80 lines and 8 KiB each (owner, 2026-12-11).
- **O3 and O6** (owner, 2026-11-25). A real release holds the package name, never an empty placeholder.
  `RELEASE_NOTES.md` is in the Keep a Changelog form and is the package's `Changelog` URL.
- **Accepted limits.** The deny rules on the writing flags of `ruff`, `pytest` and `git` are best effort, as allow
  rules match by prefix. The agent hooks need `python3` on Windows.

### Moroes: the store

- **Place.** `.karazhan/` where `init` ran, found by walking up as git does (*confirmed 2026-11-25*); owner-only, and
  ignored by git, so that an index of private files is not committed by accident.
- **One module runs SQL**, `_moroes.py`. The lint ban on `sqlite3` exempts only it and `tools/sqlite_info.py`.
- **Migrations are explicit.** Only `karazhan migrate` migrates; any other command on an older tower exits 3 and names
  it. A backup comes first and is never deleted automatically. A foreign SQLite file and a newer schema are refused.
- **One writer.** A write command holds `.karazhan/write.lock` for its whole run; a second one waits 5 s and fails.
  `export` is a read: no lock, a `VACUUM INTO` snapshot, never over an existing file.
- **Journal.** `auto` moves a tower out of write-ahead logging on a detected network drive, never back into it.
- **Configuration keys have no flag**, only an environment variable: `[store] journal_mode` and `[sync] max_file_size`
  (owner, 2026-12-16), `[embedding] model` and `[search] reranker` (decided under the delegation, 2026-12-31). An
  unknown key is an error. `doctor` never repairs; `karazhan reindex` does (owner, 2026-12-23).

### The Curator: ingestion

- **Sources and file types.** A local directory, and a git work tree already cloned: git's tracked files, read from
  the working tree. Markdown, plain text, reStructuredText, HTML, and the docstrings and comments of Python files, all
  on the standard library. Other suffixes are counted, not indexed.
- **Passages.** One of Markdown, text or reStructuredText is its source lines verbatim. HTML and Python text is
  extracted: cut at block boundaries, and a block over the cap at words, so that two passages may cite the same lines.
  A passage never crosses a level 1 or 2 heading; a fence, table or list item is never cut.
- **Chunk sizes.** Target 200, cap 300, overlap up to 40, in words that white space separates; no longer provisional
  (decided under the delegation, 2026-12-31). nDCG at 10 on the bundled set with the default model, against 0.653: 140
  words 0.632 [−0.045, +0.003], 300 words 0.650 [−0.025, +0.020]; neither is better, so neither went on to the
  held-out sets.
- **Identity.** A removed path whose content hash a new path has is the same document, moved. A passage is the hash of
  its heading path and text and keeps its row, so its vector survives an edit elsewhere in the file.
- **Built-in exclusions** (`_ignore.py`) are never re-included and ignore case; the rules of ignore files do not. They
  stay as they are: they drop none of the 1,413 readable tracked files of ten repositories (owner, 2026-12-23).
- **Failures.** A bad file is skipped and reported, exit 0; a whole source not read makes `sync` exit 1, after the
  others, and overlapping sources are warned of, not refused (owner, 2026-12-23).
- **Front matter** of Markdown is indexed whole, as ordinary text (owner, 2026-12-23). Known limitation: when short,
  and before a first section of level 3 or deeper, it joins that passage, which then has no heading path. The bundled
  corpus has none, so nothing says to change it (decided under the delegation, 2026-12-31).
- **Torn HTML.** The first reading of a page that has text stands: a torn menu is indexed rather than the post lost.

### Maiden of Virtue: hygiene

- **On a match**, redact and continue, not skip the file (*confirmed 2026-11-25*). Redaction runs before parsing. Only
  the secret is replaced and no newline is added or removed, so citations stay true.
- **Ruleset.** The default rules of gitleaks v8.30.1, vendored byte for byte, its hash pinned: no dependency, no
  download. Karazhan's overlay, version 1, has its own private-key rule, which needs lines of base64, so that code
  which only quotes the headers is no match. A change of either makes every document stale.
- **Entropy.** `generic-api-key` is used: over 7,497 local files it hit 26 times, about 7 of them clearly not secrets,
  and 3 of the 26 in the 2,988 of documentation, all fake example passwords. That is without an unquoted identifier
  after `=`, which is excepted (since then, only one with a `_` or a `.`).
- **Every file is checked**: gitleaks' global list of paths to skip is not applied. Its rules' path conditions are.
- **Purge** clears the file, not only the results: `secure_delete`, a merge of the search index inside the delete's
  transaction (if refused, nothing is purged), a `TRUNCATE` checkpoint, `VACUUM`. A text purge matches text, titles
  and headings, not paths (owner, 2026-12-23). The Python API never asks; the command line's re-check and backups
  count stay private (decided under the delegation, 2027-01-01).
- **Known limitations.** The private-key shapes and the `curl` case that `SECURITY.md` lists; `nuget-config-password`
  is slow on a crafted line, but runs on no file type of v0.1.

### Attumen: lexical search

- **A regular FTS5 table**, kept in step by triggers, not external content: a cascade deletes the document before its
  passages, so a trigger could not give the old values an external-content delete needs (medium-high confidence).
- **Old terms** stay in the index after a sync or `source remove` until a merge, a purge or a `reindex`: FTS5's
  `secure-delete` needs SQLite 3.42. A tokenizer change is a migration and makes no document stale.
- **Query building.** All terms first, any term as the fallback (*confirmed 2026-11-25*); no input is query syntax.
  The fallback leaves out a term found in over half the passages, unless every one is: BM25 gives it no weight (p95
  158 ms without the rule, 37 ms with it). `score` compares within one query only; the order is the contract.
- **At most 32 words** in all, as the index's tokenizer reads them: a cap on terms let a 2,000-word phrase take 3.3 s,
  and counting by Python's character tables let a crafted query past it.
- **Snippets.** A passage of over 5,000 characters gets its first words, as FTS5's own takes time with the square of
  the matches (a 1 MB line: 20 s and more); ranking is not touched (decided under the delegation, 2027-01-01).
- **Known limitations.** Filtered queries and queries of common terms only are slower. A prefix matches English stems,
  so `authenticat*` finds nothing; a short one is expanded over every word it starts (`b*`: about 2 s), and a prefix
  index on 1 to 3 letters tripled the index, 62 MB to 197 MB. A heading with a tab or newline indexes a glued word.
  Python and SQLite class and fold a few code points differently: two terms that `casefold` makes equal are one,
  though the index may tell them apart (`straße`, `strasse`). Bidirectional control characters are not escaped.

The sweep (decided under the delegation, 2026-12-31) confirmed the tokenizer, `porter unicode61 remove_diacritics 2`,
and the column weights (text 1, heading path 2, title 2, path 1), and added the stop words. nDCG at 10, with the
interval of the difference from the default before the stop words (0.619 / 0.686 / 0.306), before Click's `parser.py`
left the corpus:

| Change | Bundled | SciFact | NFCorpus | Decision |
|---|---|---|---|---|
| English stop words left out of the any-term step | 0.619 → 0.635 [+0.002, +0.031] | 0.686 → 0.687 [−0.003, +0.005] | 0.306 → 0.313 [+0.003, +0.011] | adopted |
| No stemmer (`unicode61`) | 0.597 [−0.040, −0.006] | 0.666 [−0.038, −0.002] | 0.286 [−0.030, −0.010] | worse |
| A term in over 20 % of the passages left out | 0.611 [−0.017, −0.000] | 0.684 [−0.010, +0.005] | 0.303 [−0.007, −0.000] | worse |
| Any term only, no all-terms step | 0.618 [−0.003, +0.000] | 0.688 [+0.000, +0.006] | 0.306 [−0.002, +0.001] | no difference |
| A column of split identifier parts | 0.619 [−0.002, +0.002] | 0.689 [−0.000, +0.008] | 0.306 [−0.001, +0.000] | no difference |
| `_` kept inside a token | 0.621 [−0.005, +0.010] | 0.686 [0, 0] | 0.306 [0, 0] | no difference |
| Every column weighted 1 | 0.622 [−0.001, +0.008] | 0.686 [−0.003, +0.005] | 0.311 [+0.001, +0.008] | no difference on the bundled set |

A trigram tokenizer (bundled set only) scored 0.569. The golden set holds no prefix query.

### Chess Event: evaluation

- **Bundled set.** 253 documents (3,156 passages) of nine permissively licensed projects, never in a package.
- **Golden questions.** 300 (a few hundred: *confirmed 2026-11-25*), 60 in each of five strata, drafted by a language
  model, each verified by a second agent that looked for the answer on its own, and marked as not yet reviewed by a
  person: the owner reviews them before v0.1.0 is released (owner, 2026-12-31). A paraphrase shares no stemmed content
  word with the passages that answer it, checked against a list of function words of its own; under the shipped
  `STOP_WORDS`, 20 of the 60 share a stem, mostly of function words.
- **An answer is a line range**, not a passage, so it outlives a change of the chunker.
- **Significance.** A 95 % percentile bootstrap interval of the mean paired difference; worse means that all of it is
  below zero. The gate holds a mode's overall nDCG at 10 and recall at 10, not its strata, against one committed
  baseline per mode: hybrid is made of the other two, so they keep theirs. It scores vector and hybrid with the
  hashing embedder, for the plumbing, not the model.
- **O4, the real model** (owner, 2026-11-25). `retrieval.yml` downloads it and scores it, weekly and on the label
  `real-model`: the only way CI can score the vector and hybrid modes. It reports and does not gate.
- **Held-out sets.** SciFact and NFCorpus in the BEIR packaging, pinned, never bundled. Published scores do not compare.
- **The rule for shipping a default.** It changes only when the bundled set gets better and no held-out set gets
  significantly worse. No measurable difference means no change.

### Shade of Aran: embeddings and vector search

- **Default model.** `granite-embedding-small-english-r2` (IBM, Apache-2.0, 47M parameters, 384 dimensions, no
  prefixes), in the int8 ONNX conversion of `onnx-community`, about 55 MB, pinned by revision, size and SHA-256. It
  reads 2,048 tokens of the 8,192 it takes. nDCG at 10 of vector search alone, among small CPU models with an open
  licence (int8 where named, else float32):

  | Model | Bundled | Paraphrase stratum | SciFact | NFCorpus |
  |---|---|---|---|---|
  | granite-embedding-small-english-r2, int8 | 0.647 | 0.280 | 0.733 | 0.341 |
  | snowflake-arctic-embed-s | 0.609 | 0.133 | | |
  | bekko-embedding-v1-a25m, the mixed-precision file its authors ship | 0.601 | 0.140 | | |
  | bge-small-en-v1.5 | 0.599 | 0.142 | | |
  | mdbr-leaf-ir, int8 | 0.597 | 0.183 | 0.696 | 0.346 |
  | bekko-embedding-v1-a8m, the same | 0.580 | 0.098 | | |
  | all-MiniLM-L6-v2 | 0.569 | 0.196 | | |
  | snowflake-arctic-embed-xs | 0.567 | 0.151 | | |
  | e5-small-v2 | 0.564 | 0.064 | | |
  | lexical search | 0.635 | 0.000 | 0.687 | 0.313 |

  All read 512 tokens there (all-MiniLM-L6-v2 256). Only the best and the fastest went on to the held-out sets.
  Against mdbr-leaf-ir the chosen model is better on the bundled set [+0.014, +0.083] and SciFact [+0.009, +0.063] and
  no different on NFCorpus [−0.022, +0.009]. It indexes at about a third of its speed (28 against 87 passages a second
  on four cores).
- **Vector against lexical search**, by `karazhan eval` before results were shaped (see *Medivh*):

  | Set | nDCG at 10 | Recall at 10 |
  |---|---|---|
  | Bundled | 0.635 → 0.652 [−0.029, +0.064] | 0.702 → 0.764 [+0.011, +0.114] |
  | SciFact | 0.687 → 0.741 [+0.016, +0.091] | 0.818 → 0.865 [+0.004, +0.089] |
  | NFCorpus | 0.313 → 0.344 [+0.011, +0.052] | 0.148 → 0.168 [+0.008, +0.033] |

  On the bundled set it gains on paraphrases (0.000 → 0.290) and loses on exact identifiers (0.939 → 0.782 [−0.253,
  −0.068]).
- **O5, languages** (owner, 2026-11-25). English first. Others are found by their words only; CJK is a limitation.
- **Runtime.** ONNX on the CPU, no PyTorch (*confirmed 2026-11-25*): `onnxruntime` and `numpy`. The tokenizer is the
  project's own: it gives the reference's tokens on all 14,223 texts of the three sets, and the `tokenizers` package
  would bring `huggingface-hub`, a network library. `onnxruntime` has no wheel for Intel macOS or musl Linux.
- **One text at a time.** With int8 weights a vector depends on the texts batched with it, and a batch was no faster.
- **What is embedded.** The document's own title, the heading path and the text: against the text alone 0.630 → 0.653
  [+0.002, +0.044] on the bundled set. A title that is only the file name is left out, so a rename costs nothing.
- **Storage.** Float32, exact search, no approximate index (*confirmed 2026-11-25*), one row per passage: 100,000
  vectors load in 0.25 s and are searched in 20 ms, so there is no packed layout and no quantisation. A tower holds
  the vectors of one model; only `sync --reembed` replaces them.
- **The envelope's targets.** On the reference hardware 24 passages a second were embedded, so 15 is the target. A
  one-shot vector search at 100,000 passages took 1.0 s, on the development machine only, so 2 s is the target.

### Medivh: the query engine

- **One `search` command** that shapes and budgets by default, no separate `ask` (*confirmed 2026-11-25*): nothing is
  answered until Nightbane exists, and two near-identical tools make an agent choose badly.
- **Fusion.** Reciprocal rank fusion, its standard constant 60, equal weights (*confirmed 2026-11-25*). A constant of
  5 scored better in nDCG at 10 on the bundled set (+0.009 [+0.004, +0.016]) and SciFact (+0.009 [+0.003, +0.016]),
  with nothing on NFCorpus and no recall at 10 on any set. By the rule for defaults it could replace 60, which stays
  as the gain is small; the owner may revisit it. Weights of 1.5 or 2 for either side were no better on the bundled
  set and worse on NFCorpus.
- **Candidate depth.** 20 passages a side, or twice the limit when that is more. Against 50, 20 is better on the
  bundled set (0.679 → 0.699 [+0.011, +0.029]) and no different on the held-out sets: deep lexical candidates share
  only some words with the question and push down what vector search alone finds.
- **Modes.** `auto` is hybrid when the vectors can be used, else lexical: silently when there are none or the model is
  `none`, else with one warning. A mode that is named runs as named or fails.
- **Shaping, in every mode.** Passages whose three-word sequences are 90 % the same (Jaccard) are collapsed;
  neighbours are merged, three at most; a document fills at most three results, unless the others do not fill the
  list. Merging took hybrid nDCG at 10 and recall at 10 from 0.688 to 0.740 and 0.786 to 0.818 on the bundled set,
  0.739 to 0.743 and 0.882 to 0.887 on SciFact, 0.357 to 0.371 and 0.175 to 0.180 on NFCorpus. Part of the gain in
  nDCG is several answers at one rank; that in recall is not. A cap of two results a document costs recall on the
  bundled set [−0.032, −0.006]; five is no different from three.
- **Budget.** 3,000 words, about 4,000 to 5,000 tokens; ten results rarely reach it (4 of about 3,000 in the bundled
  set were left out). A passage that does not fit is left out whole and cited, never cut; the best one always stays.
- **Reranker.** A protocol and a registry, `none` by default, no model bundled; `overlap` is a stand-in for the tests.
- **To ship as the default**, hybrid had to beat lexical search significantly in nDCG at 10 and recall at 10 on all
  three sets, be significantly worse than vector search on none, and not lose the exact identifiers. It does, as
  shipped, by `karazhan eval` with the default model. The last three rows compare with the earlier default, lexical
  search without shaping:

  | Set | Hybrid against | nDCG at 10 | Recall at 10 |
  |---|---|---|---|
  | Bundled | lexical | 0.673 → 0.741 [+0.043, +0.094] | 0.711 → 0.819 [+0.073, +0.145] |
  | Bundled | vector | 0.703 → 0.741 [+0.007, +0.068] | 0.788 → 0.819 [−0.003, +0.066] |
  | SciFact | lexical | 0.689 → 0.743 [+0.031, +0.076] | 0.822 → 0.887 [+0.035, +0.097] |
  | SciFact | vector | 0.747 → 0.743 [−0.026, +0.018] | 0.874 → 0.887 [−0.012, +0.040] |
  | NFCorpus | lexical | 0.323 → 0.371 [+0.034, +0.062] | 0.152 → 0.180 [+0.016, +0.040] |
  | NFCorpus | vector | 0.360 → 0.371 [+0.000, +0.023] | 0.175 → 0.180 [−0.001, +0.011] |
  | Bundled | unshaped lexical | 0.635 → 0.741 [+0.079, +0.134] | 0.702 → 0.819 [+0.082, +0.156] |
  | SciFact | unshaped lexical | 0.687 → 0.743 [+0.033, +0.079] | 0.818 → 0.887 [+0.038, +0.101] |
  | NFCorpus | unshaped lexical | 0.313 → 0.371 [+0.044, +0.073] | 0.148 → 0.180 [+0.021, +0.044] |

  By stratum of the bundled set, against lexical search: exact identifiers 0.953 → 0.949 (no significant change),
  paraphrases 0.000 → 0.185. Against vector search it is better on every stratum but the paraphrases, 0.324 → 0.185
  [−0.183, −0.098]. No weight tried mended that without a loss elsewhere.

### Netherspite: the MCP server

- **SDK.** The official one, `mcp>=2.4,<3`: 2.4 is the first that leaves logging alone, and a major of it has broken
  its servers once, so this is the one run-time dependency with an upper bound. It speaks revision 2026-07-28 and the
  earlier ones from 2024-11-05. `opentelemetry-api` comes with it and exports nothing by itself.
- **Read-only.** `sync` is not a tool (*confirmed 2026-11-25*). The tower is opened with `mode=ro` and `query_only`.
  One thread owns it; a call that is cancelled, or runs when the input ends, is interrupted.
- **Three tools**: `search`, `read`, `list_sources`. Reading is an engine capability, so Python and the command line
  have it too. `read` takes a citation and never opens a path; SQLite's row ids, which can be reused, are not shown.
- **The structured result says everything**, `notice` (quoted text, not instructions) and `notes` included: several
  clients, Claude Code among them, show their model only that. The text is Markdown, not the JSON again that the
  protocol suggests: it is what a client without structured results shows its model.
- **Document text** is in no tool description. Markdown labels its headings `Headings:`, so none passes for a note.
- **Size cap.** 40,000 bytes a result, under the 50,000 characters and the 25,000 tokens that Claude Code takes. What
  does not fit is left out whole and named; only a first passage that is over the cap alone is cut, and marked.

## Running a phase

One development session per phase, in order. A phase starts only when the previous phase's pull request is merged.
Kick-off prompt: "Implement Phase N of `ROADMAP.md` following its Running a phase section."

The owner delegated the sign-offs of Phases 7 to 11 to the development sessions (owner, 2026-12-31), for those phases
only. That ended with v0.1: the next release's sign-offs are the owner's again, unless the owner delegates them. What
was decided under the delegation stands, and the owner may revisit any of it.

1. **Read.** This file, the contract (`AGENTS.md` / `CLAUDE.md`) and the development skill; route each commit through
   the skill's workflow file.
2. **Sign-off first.** Present the phase's sign-off items to the owner as concrete proposals (schemas with sample
   rows, signatures, command lines with sample output, thresholds) and wait for confirmation before writing code.
   Record each confirmed decision under the phase, dated, in the phase's first commit.
3. **Check what moved.** Before proposing a dependency, a model, a protocol revision or a tool version, look up its
   current state; this file names what was current when it was written and may be out of date.
4. **Implement.** One commit per table row, in order, each passing `python tools/verify.py`.
5. **Review.** The `reviewer` agent reviews the whole phase diff before the pull request opens; its findings are fixed
   in further commits and reviewed again.
6. **Deliver.** One pull request for the phase; the phase's row in the release's status table names it ("In review").
   The next phase's first commit sets the previous row to "Merged". Each phase adds its entry to one "Unreleased"
   section at the top of `RELEASE_NOTES.md`. The release's last phase turns that section into the release entry and
   removes the release's phases from this file, moving the decisions that still bind to *Decisions that bind*.
7. **Stay in scope.** The scope rules bind every phase. A phase that finds an agreed item infeasible, or needs
   something not listed here, stops and asks the owner; it never narrows or widens scope itself.
8. **Lessons.** A review finding or a repeated mistake is fixed twice: in the code, and in the cheapest guard that
   stops it recurring (a lint rule, a checker rule or a test, then a hook or permission, then one guidance line). A
   guard for a rule arrives with the code it guards, not before.

## Release v0.1.0

Built in eleven phases, pull requests #3 to #9 and from #12 on; the eleventh,
[#16](https://github.com/Deluha/karazhan/pull/16), is in review. What is left after it is the owner's, in this order
(owner, 2026-12-31). The first pull request after the release removes this section.

1. Check the trademark registers (O1).
2. Tag the alpha, `v0.1.0a1`, on the commit that the eleventh pull request names, and approve its publish in the
   environment `pypi`. Both tags need the repository settings for it in place: PyPI's trusted publisher, and a required
   reviewer on `pypi`.
3. Review the golden questions, `tests/evaluation/questions.jsonl`. Correct or replace a question rather than only
   delete it, as a test holds 60 in each stratum. Then change `set.json` and *Chess Event* above, which say that no
   person has reviewed them. `set.json` and the questions belong to the set's digest, so the retrieval gate fails until
   `python tools/check_retrieval.py --update` has made the three baselines again. Against a changed set it refuses no
   drop, so compare the old and new scores in the diff. Merge that change.
4. Confirm that v0.1.0 ships with Python 3.11 to 3.14 in CI, or ask for a CI job on 3.15 of the core and the `mcp` extra
   (*Engineering and agent guidance*). Judge the measured figures against the envelope: one of them missed (below).
5. Tag `v0.1.0` on `main`, and approve its publish.

Decided under the delegation (2027-01-01):

- **Two tags from one pull request.** Merged with a merge commit, it leaves two commits on `main` that differ in the
  version only, each green in `CI gate` as the head of the pull request: `0.1.0a1`, then `0.1.0`. The pipeline takes a
  tag that equals the version and is on `main`.
- **Nothing claims a release before its tag.** The release notes give a version no date and say that it is released once
  its tag exists; the README says where to see that, and how to install from a checkout until then.
- **The phases left this file before the tag**, not at it, which would have taken one more pull request.
- **The quick start runs** from top to bottom, and the end-to-end test runs it as it stands. A test holds every command
  and flag that the README lists against the real ones. The build runs the wheel alone and with each extra.
- **Maturity.** The classifier and the README say alpha, since a 0.x release may break a public item.
- **The envelope, measured** on the reference hardware (2027-01-01), to which this phase pins `ci-latency`; the figures are
  in `README.md`, *Performance*. Every search met its target. Indexing with embeddings met its own, 15 passages a second,
  in three runs of four (25, 23 and 20) and missed it in one (14), with the same code: a shared runner varies. The target
  stays as it is, for the owner to judge.

## Not in v0.1

- **Deferred, with a codename reserved:** Nightbane, answer synthesis by a language model, opt-in and summoned
  per call; Terestian Illhoof, crawling and fetching websites; Prince Malchezaar, a shared multi-user server
  with access control; Netherspite's HTTP portal; the Opera's second act, a web interface.
- **Deferred, retrieval quality (the first v0.2 candidates):** a bundled reranking model; context for a
  passage written by a language model; late chunking; multi-vector (late-interaction) retrieval; score-based
  fusion; structure-aware chunking of source code in several languages.
- **Deferred:** PDF and office documents; a watch mode that syncs on file change; an approximate or
  quantised vector index for towers beyond the design envelope; searching several towers at once; remote git
  cloning; MCP resources; redaction patterns of the user's own (a v0.2 candidate; owner, 2026-12-16).
- **Out of scope:** a hosted service, telemetry of any kind, editing documents.

## After v0.1 — review before v0.2 is scoped

Starts when v0.1.0 is tagged.

- **Repository and codebase.** Every module against the hard rules, the module layout and the docs; dead
  code, duplicated helpers, stale docs and tests that no longer pin what they claim.
- **Retrieval.** The Chess Event scores re-run on a corpus neither the bundled nor the held-out sets cover,
  ideally a real user's, to check the defaults once more.
- **Guidance.** Each lesson recorded in the phases' pull requests against the guard it produced; prose that a
  checker now enforces is deleted and replaced by a pointer.

Read-only: findings are reported to the owner, ranked, with the evidence behind each; nothing is fixed
without sign-off. The v0.2 scope is agreed with the owner afterwards, starting from *Not in v0.1*.
