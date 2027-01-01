# Karazhan — Roadmap

The planned scope of the next release. `RELEASE_NOTES.md` records what shipped; this file records
what is planned. A release's section leaves this file when the release is tagged. Owner decisions are dated.
An item marked *confirmed* is a default the owner accepted on that date, including those that came from the
independent review of 2026-11-25; its exact form is still shown at the phase's sign-off.

## What Karazhan is

A local-first knowledge library, open source under the MIT license. It ingests the documents a person or a
team already has (Markdown, text, HTML, reStructuredText, Python docstrings, in local folders and git
repositories), indexes them into one SQLite file, and returns ranked, cited passages. It is reachable three
ways on one engine: a command line, a Python API, and an MCP server, so that AI coding agents can consult the
library instead of guessing.

What sets it apart from the retrieval projects that already exist:

- **One file, no services.** A library is a single SQLite database (a *tower*). No server, no vector
  database, no account. `karazhan export` writes one self-contained file that moves the library.
- **Offline by default.** Indexing and search make no network call. Nothing leaves the machine unless a
  remote source or a model download is switched on explicitly.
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

## v0.1 — The Guardian's Library

Goal: a person points Karazhan at folders and repositories, and they or their AI agent get the right passage,
with its citation, in well under a second, entirely on their own machine.
Constraint: every CPython version from 3.11 that is not end-of-life, one SQLite file per tower, no service
to run.

### Scope rules (set 2026-11-25; the owner delegated the scope to the planning session)

- **Local and offline.** No network call at import, index, search or test time. A component that needs the
  network (a model download, a public evaluation set) runs only on an explicit command, and what it
  downloads is pinned to a revision and verified by checksum.
- **Retrieval only.** v0.1 returns ranked, cited passages. It generates no text and calls no language model.
- **Every result is cited.** No surface returns a passage without its citation. Retrieved text is data: no
  component executes it or follows instructions found in it, and no surface serves text that was not stored
  in the tower.
- **Read-only towards sources.** Karazhan never writes to, moves or deletes a source file or repository.
- **One engine, every surface.** A retrieval capability is implemented once and exposed by the Python API
  and the command line in the same pull request, and by the MCP server once Phase 10 has shipped.
- **Measured retrieval.** From Phase 7 on, a change to query building, ranking, chunking or embedding states
  its Chess Event scores before and after in the pull request. A significant drop needs the owner's sign-off.
  A default is tuned on the bundled set only with held-out evidence that it generalises.
- **Reproducible index.** A tower records what built it (parser, chunker, tokenizer, redaction ruleset,
  embedding model revision and settings). A change to one of them marks stale only what it invalidates.
- **Few dependencies.** The core installs with the standard library plus the few packages a phase's sign-off
  confirms. Embeddings and the MCP server are optional extras.
- **Stable contracts.** What is public is written down (Phase 1) and changes only with a release-notes entry.
  Machine-readable output carries a schema version. A newer Karazhan always opens an older tower.
- **Delivery.** One pull request per phase, several commits each. Database schema changes ship as numbered,
  forward-only migrations that are never edited once merged.
- **Sign-off.** Each phase lists what the owner confirms before its code is written.
- **Naming.** New systems take a Karazhan codename from the table above; a new codename is an owner decision.

### Design envelope (owner, 2026-11-25)

Measured on reference hardware named at the Phase 3 sign-off, by a CI check on a generated tower from
Phase 6 on, not first at release.

| Measure | Target |
|---|---|
| Tower size | up to 100,000 passages (roughly 10,000 documents) on a laptop |
| Lexical search, 95th percentile, warm process | under 100 ms at the size above |
| Hybrid search, 95th percentile, warm process (Python API, MCP server) | under 500 ms at the size above, exact vector search, no approximate index |
| One-shot command (`karazhan search`, cold start) | under 2 s at the size above; it pays interpreter start, model load and vector load (set in Phase 8) |
| Indexing throughput with embeddings | at least 15 passages a second; embedding is resumable after an interruption (set in Phase 8) |
| Re-sync of an unchanged source | no document re-parsed, no passage re-embedded; a renamed file and an unchanged passage of an edited file are not re-embedded either |
| Platforms | Linux, macOS and Windows, tested in CI from Phase 1 |

### Delegation for Phases 7 to 11 (owner, 2026-12-31)

- The owner delegated the sign-off of the remaining phases of v0.1 to the development sessions: each session
  takes the option best supported by evidence and records it, dated and marked *decided under the delegation*,
  under its phase. The scope rules and every decision already confirmed stand. The owner may revisit any of them.
- A phase's pull request is merged by its session once `CI gate` passes and the review has nothing important
  left; the next phase then starts in a new session, on the same working branch.
- The golden questions are cross-checked by independent agents and marked as not yet reviewed by a person;
  the owner reviews them before v0.1.0 is released.
- The owner pushes the tags of both releases, `v0.1.0a1` (due since Phase 6.1) and `v0.1.0`, and checks the
  trademark registers first (O1). The phases do not wait for the alpha.

### Status

| Phase | Status | Pull request |
|---|---|---|
| 1 — Foundations: engineering | Merged | [#3](https://github.com/Deluha/karazhan/pull/3) |
| 2 — Foundations: agent guidance | Merged | [#4](https://github.com/Deluha/karazhan/pull/4) |
| 3 — Moroes: the store | Merged | [#5](https://github.com/Deluha/karazhan/pull/5) |
| 4 — The Curator: ingestion | Merged | [#6](https://github.com/Deluha/karazhan/pull/6) |
| 5 — Maiden of Virtue: hygiene | Merged | [#7](https://github.com/Deluha/karazhan/pull/7) |
| 6 — Attumen: lexical search | Merged | [#8](https://github.com/Deluha/karazhan/pull/8) |
| 6.1 — Corrections after the review | Merged | [#9](https://github.com/Deluha/karazhan/pull/9) |
| 7 — Chess Event: evaluation | Merged | [#12](https://github.com/Deluha/karazhan/pull/12) |
| 8 — Shade of Aran: embeddings and vector search | Merged | [#13](https://github.com/Deluha/karazhan/pull/13) |
| 9 — Medivh: the query engine | Merged | [#14](https://github.com/Deluha/karazhan/pull/14) |
| 10 — Netherspite: the MCP server | Merged | [#15](https://github.com/Deluha/karazhan/pull/15) |
| 11 — Release v0.1.0 | In progress | |

### Owner decisions from the review (owner, 2026-11-25)

All six recommendations were accepted. The phase named applies each one.

| # | Decision | Decided | Phase |
|---|---|---|---|
| O1 | The notice says the project "has nothing to do with World of Warcraft" while it is named after one of its raids; a reader can take the two as contradictory | The owner's wording is kept as it stands in *Name and homage*. The owner checks the trademark registers before the first release; this file is not legal advice | 1 |
| O2 | `AGENTS.md` as the tool-neutral contract for every coding agent, with `CLAUDE.md` importing it and adding the Claude-only parts | Yes | 2 |
| O3 | An alpha release `0.1.0a1` on PyPI once lexical search works (after Phase 6), which also holds the package name with a real release | Yes; an empty placeholder is not published; tagged after Phase 6.1, not after Phase 6 (owner, 2026-12-23) | 6 |
| O4 | A CI job that downloads the pinned embedding model to score the real retriever, on a schedule and on a label | Yes; it is the only way CI can score the vector and hybrid modes | 8 |
| O5 | Language scope of the default tokenizer and embedding model | English first; other languages work lexically where the tokenizer allows, CJK is a documented limitation | 6, 8 |
| O6 | `RELEASE_NOTES.md` or `CHANGELOG.md` | Keep `RELEASE_NOTES.md`, written in the Keep a Changelog form and linked as the package's `Changelog` URL | 1 |

### Running a phase

One development session per phase, in order. A phase starts only when the previous phase's pull request
is merged. Kick-off prompt: "Implement Phase N of `ROADMAP.md` following its Running a phase section."

1. **Read.** This file, the contract (`AGENTS.md` / `CLAUDE.md`) and the development skill; route each commit
   through the skill's workflow file. Phases 1 and 2 create those files, so they read this file only.
2. **Sign-off first.** Present the phase's sign-off items to the owner as concrete proposals (schemas with
   sample rows, signatures, command lines with sample output, thresholds) and wait for confirmation before
   writing code. Record each confirmed decision under the phase, dated, in the phase's first commit.
3. **Check what moved.** Before proposing a dependency, a model, a protocol revision or a tool version, look
   up its current state; this file names what was current on 2026-11-25 and may be out of date.
4. **Implement.** One commit per table row, in order, each passing `python tools/verify.py` (in Phase 1,
   from the commit that adds it).
5. **Review.** The `reviewer` agent reviews the whole phase diff before the pull request opens; its
   findings are fixed in further commits and reviewed again.
6. **Deliver.** One pull request for the phase; the phase's Status row names it ("In review"). The next
   phase's first commit sets the previous row to "Merged". Each phase adds its entry to one
   "Unreleased" section at the top of `RELEASE_NOTES.md`; Phase 11 turns it into the release
   entry and removes the v0.1 section from this file.
7. **Stay in scope.** The scope rules bind every phase. A phase that finds an agreed item infeasible, or
   needs something not listed here, stops and asks the owner; it never narrows or widens scope itself.
8. **Lessons.** A review finding or a repeated mistake is fixed twice: in the code, and in the cheapest guard
   that stops it recurring (a lint rule, a checker rule or a test, then a hook or permission, then one
   guidance line). A guard for a rule arrives with the code it guards, not before.

### Phase 1 — Foundations: engineering

Builds no product feature. Everything here is independent of any coding agent.

| Commit | Content |
|---|---|
| 1 | Package skeleton in the `src/karazhan/` layout: `pyproject.toml` (single `version`, SPDX `license = "MIT"` with `license-files`, project URLs, dev tools as dependency groups, not a published extra), a committed lockfile for the development environment, `py.typed`, a `karazhan --version` command, `tests/` with one test, `.gitignore`, `.editorconfig`, `.devcontainer/devcontainer.json`, `tools/setup_dev_env.py` as the one documented set-up path. |
| 2 | Lint, format and types: `ruff check` and `ruff format`; a strict type check that gates from this commit on. Mechanical rules use an existing lint rule where one exists (no `print`, banned imports) rather than a custom checker. |
| 3 | Tests: `pytest` with a coverage floor, Hypothesis available for property tests, and a fixture that makes any network connection raise, so "offline" is tested, not promised. |
| 4 | `tools/verify.py`: lint, format check, type check, tests, one pass/fail table. Later phases add their steps to it. |
| 5 | `.pre-commit-config.yaml` (secret scan of staged changes, ruff, a fast `pytest` at pre-push) and `.gitleaks.toml`. |
| 6 | CI under `.github/workflows/`: `ci-tests` on Linux, macOS and Windows and on every supported Python version, plus one job on the lowest declared dependency versions and one on the oldest supported SQLite; every job prints its SQLite version and compile options. `ci-pre-commit` (every hook on the whole tree, then a pinned, checksum-verified secret scan of the commits and the tree). Workflow linting with `actionlint` and a workflow security audit, both gating. All of it ends in one `CI gate` job to require. Hardening: third-party actions pinned to a full commit SHA, read-only default token permissions, no credential left in the checkout, no `pull_request_target`. |
| 7 | Release pipeline, rehearsed now and not first at release: a build job (sdist and wheel, metadata check, install-from-wheel smoke test of the bare core) and a separate publish job that alone holds the publishing permission, runs in a protected environment the owner approves, uses PyPI trusted publishing (no stored token) and publishes with attestations. Rehearsed against TestPyPI. |
| 8 | `.github/dependabot.yml` (Python dependencies and GitHub Actions, weekly, with a cooldown), `.github/CODEOWNERS`, `.github/pull_request_template.md`, issue forms (bug, feature, a link to private security reporting). |
| 9 | Permanent docs: `README.md` (what it is, codenames, install, quick start, documentation layers, the homage notice verbatim), `CONTRIBUTING.md` (set-up, QA gates, branch and pull request flow, commit messages, contributions are under the MIT license), `CODE_OF_CONDUCT.md`, `SECURITY.md` (private reporting, supported versions), `RELEASE_NOTES.md` with the "Unreleased" section, and the stability policy below. |

Stability policy (*confirmed 2026-11-25*): public is what `karazhan` exports in `__all__`, the commands and flags, the
configuration keys, the exit codes, the `--json` output and the MCP tools; everything else is private. While
the version is 0.x a minor release may break a public item, with a release-notes entry. Machine-readable
output carries `schema_version`. A newer Karazhan opens and migrates any older tower; there is no downgrade.

Owner checklist (repository settings, done by the owner): turn on secret scanning with push protection, private vulnerability reporting and code scanning; a ruleset on
`main` requiring `CI gate` (no required approval while there is one maintainer); the PyPI and TestPyPI
trusted publishers and the protected environment.

Sign-off: the build backend; the type checker; the coverage floor; the supported Python versions
and the minimum SQLite version; the command-line library (*confirmed 2026-11-25:* `click`); the minimum
Python version (*confirmed 2026-11-25:* 3.11); the stability policy.

Confirmed at sign-off (owner, 2026-12-09):

- Build backend: `hatchling`.
- Type checker: `mypy --strict`, gating from commit 2.
- Coverage floor: 90 %, line and branch coverage of `src/karazhan`.
- Supported Python versions: 3.11, 3.12, 3.13 and 3.14 on Linux, macOS and Windows; 3.15 joins once it is
  final.
- Minimum SQLite: 3.37.2 (Ubuntu 22.04), tested by the oldest-SQLite job on an `ubuntu-22.04` runner.
- The stability policy as worded above.
- Dependencies: `click>=8.1` at run time. Development groups locked in `uv.lock`: `ruff`, `mypy`, `pytest`,
  `pytest-cov`, `hypothesis`, `pre-commit`; the offline fixture is the project's own, not `pytest-socket`.
  `uv` drives the development environment through `tools/setup_dev_env.py`. CI-only, pinned and verified:
  `gitleaks`, `actionlint`, `zizmor`.

### Phase 2 — Foundations: agent guidance

Installs the process every later phase follows. It guards only what exists: a rule about the store or the
registries gets its mechanical guard in the phase that creates them.

| Commit | Content |
|---|---|
| 1 | The contract: `AGENTS.md` holds the operating principles, the workflow for any change, the hard rules in short form and the ask-first list; `CLAUDE.md` imports it and adds the Claude-only parts (O2). At most 80 lines and 8 KiB each. |
| 2 | The development skill `.claude/skills/karazhan-development/`: `SKILL.md` is a routing table that names the ONE file holding each task's detail. References: `conventions.md` (full form of each hard rule, simplicity audit, error handling), `style.md` (comments, console messages, CLI flags and exit codes), `architecture.md` (module map, codenames, naming), `qa-and-ci.md` (gates, the verify command, workflows, dependency policy), `checkers.md` (what each guard parses), `recipes.md` (grep-before-coding, the Implementation Decision format, orchestration, the lessons loop), and `workflows/changing-guidance.md`. Later phases add one workflow file and one routing row each. `evals/evals.json` holds routing and ask-first prompts to run by hand before a guidance change merges. |
| 3 | Agents under `.claude/agents/`: `implementer` (writer, from a complete brief), `reader` (read-only, for reads over three files), `reviewer` (independent diff review, never the author, never edits), `scribe` (notes outside the repository, never committed). Model tier and effort live only in the agent frontmatter and one roles table in `recipes.md`, as tier aliases, never dated model identifiers. |
| 4 | Checkers under `tools/`, each with its tests and its step in `tools/verify.py`: `check_guidance_integrity.py` (pointers and anchors resolve, the contract's budget, one routing row per reference, pointer-only rules and command skills) and `check_docs_sync.py` (a code change in a documented area moves its `README.md`; `[skip-docs]` on its own line in the commit body is the escape hatch; it runs in CI against the pull request base as `ci-docs-sync`, and locally through the verify). `check_conventions.py` starts with the rules no lint rule covers and grows with the lessons loop. |
| 5 | Hooks and settings: `.claude/settings.json` (allow the verify, checker, `pytest`, `ruff` and read-only `git` commands; `ask` on the guidance machinery and CI paths; deny reads of `.env`, key and certificate files), `.claude/hooks/session-start.sh` (dev set-up in cloud sessions through `tools/setup_dev_env.py`, skipped when nothing that decides the install changed), `.claude/hooks/post_edit_check.py` (lint and the convention checker after a Python edit; never blocks on its own error). |
| 6 | Path rules `.claude/rules/` and command skills: `/verify`, `/review-diff`, `/guidance-change`. Both kinds stay pointer-only: they name the workflow file and its ask-first gate, nothing more. The pull request template gains its process sections. Docs and release-notes entry. |

What the guidance says (owner, 2026-11-25; the final wording is shown at sign-off):

- **Operating principles.** (1) Flag uncertainties: ask, do not assume; validate every request against the
  repository's patterns and flag a conflict rather than silently comply; unattended, take the most reasonable
  reading and record the assumption. (2) The orchestrator designs and signs off, the writer implements, the
  reader reads, the reviewer reviews; the orchestrator makes only small edits itself (one file, about 20
  changed lines at most, no ask-first item, no new logic). (3) Be concise: lead with the outcome, and never
  drop the confidence label on an architectural call, the flag on a pattern conflict, or the better approach
  when one exists. (4) Modular, single source of truth: one canonical definition per helper and constant;
  few surgical changes over sweeping refactors.
- **Workflow for any change.** Understand the request → route through the skill and read the routed file →
  grep the established pattern → validate against it and flag conflicts → implement → verify → update the
  changed area's docs → simplicity audit and the `reviewer` agent on every non-trivial diff.
- **Hard rules.**
  1. Registries are imported, never hardcoded: sources, parsers and embedders are looked up in their one
     registry.
  2. Shared helpers are reused, never re-implemented. The engine never prints: it logs through `logging` and
     returns values; only the Opera renders. Standard output carries the result and nothing else; banners,
     progress and diagnostics go to standard error.
  3. Offline by default: no network call at import, index, search or test time.
  4. No files the user did not ask for: `tests/` is the only test location, no markdown beyond the
     permanent docs.
  5. Moroes is the only writer: every SQLite statement lives in the store module, and a schema change is a
     new numbered migration.
  6. A retrieval change carries its Chess Event scores (binding from Phase 7).
  7. Docs move with the code.
  8. Entry points hold only their flow: a command parses, calls the engine and renders; logic lives in
     private `_*.py` engine modules behind the package facade.
  9. One engine, every surface: a capability ships on the Python API and the command line together, and on
     the MCP server once it exists.
- **Ask first.** The schema of a merged migration and any destructive step; query building, ranking, fusion
  and chunking defaults; the embedding model default; anything that sends or downloads data; the citation
  format; anything the stability policy calls public; a new dependency; a new codename; redaction rules; a
  Chess Event threshold; the guidance machinery and CI (`AGENTS.md`, `CLAUDE.md`, `.claude/settings.json`,
  `.claude/agents/`, `.claude/hooks/`, `.github/workflows/`, `.pre-commit-config.yaml`, `.gitleaks.toml`).
- **Pull request template sections.** Summary; Changes; Docs updated; QA gates run; Review agents run; Not
  tested live / to do by hand; Lessons (each finding and the guard added); Schema changes; Retrieval scores
  (Chess Event, before and after); Ask-first items touched.
- **Commit messages.** Imperative subject of at most 72 characters; the body says why when it is not obvious.

Sign-off: the hard rules and the ask-first list as worded above; the agents' tiers and tool lists; the
contract's budget.

Confirmed at sign-off (owner, 2026-12-11):

- The hard rules as worded above, with two changes: rule 4 also allows the markdown of the guidance
  machinery, and rule 6 says "before and after". The rule against reading, printing or committing secret
  values stands beside them.
- The ask-first list as worded above, with the guidance machinery widened to all of `.claude/`, and three
  items from the interim `CLAUDE.md` added: an owner decision, a scope rule, the design envelope or a
  phase's content in this file; the homage notice in `README.md`; repository settings, publishing, tagging
  or releasing.
- The agents, by tier alias and effort: `implementer` on `sonnet`, high (Read, Grep, Glob, Edit, Write,
  Bash); `reader` on `haiku`, low (Read, Grep, Glob); `reviewer` on `opus`, high (Read, Grep, Glob, Bash;
  Edit, Write and NotebookEdit disallowed); `scribe` on `haiku`, low (Read, Write, with a hook in its
  frontmatter that refuses a write inside the repository).
- The contract's budget: at most 80 lines and 8 KiB for each of `AGENTS.md` and `CLAUDE.md`.
- `CLAUDE.md` names the cloud environment `karazhan-dev` (package registries and
  `test-files.pythonhosted.org` allowed) and how to install a release from TestPyPI.
  Since 2026-12-28 it names the shared `open-source-dev`, which replaced `karazhan-dev`.
- After the phase review (owner, 2026-12-11): the TestPyPI install takes only Karazhan's wheel from
  TestPyPI and every dependency from PyPI; deny rules block the known writing flags of the allowed
  `ruff`, `pytest` and `git` commands, best-effort as allow rules match by prefix; the build job runs
  the tests from the unpacked sdist; hooks needing `python3` on Windows is accepted and documented.
  CI also runs the rehearsal's build path on every change (`ci-build-rehearsal`).

### Phase 3 — Moroes: the store

| Commit | Content |
|---|---|
| 1 | Tower layout and configuration: where a tower lives (*confirmed 2026-11-25:* `.karazhan/tower.db` and `.karazhan/config.toml` in the directory where `karazhan init` ran, overridable by `--tower` and `KARAZHAN_TOWER`); found from a subdirectory by walking up, as git does (*confirmed 2026-11-25*). `init` creates the tower readable by its owner only and writes a `.karazhan/.gitignore`, so an index of private files is not committed by accident. Configuration precedence: flag, environment, file, default. |
| 2 | Schema and migration runner: `sources`, `documents`, `passages`, `meta`; numbered, forward-only SQL migrations, one transaction each. A tower carries an application id and a schema version: a foreign SQLite file and a newer schema are refused. A backup is taken through SQLite's own backup mechanism before a migration. A test migrates a committed fixture tower from every past schema version. |
| 3 | The store API: the one module that opens connections and runs statements (foreign keys on, a busy timeout, one writer at a time with a clear message for the second). Write-ahead logging with a checkpoint at the end of every write command; a fallback journal mode where the location does not support it (network drives). The build fingerprint in `meta` (scope rule "Reproducible index"). A start-up check that the SQLite build has FTS5 and the minimum version, with a clear message when it has not. The lint ban on SQLite access outside the store (hard rule 5). |
| 4 | Commands `karazhan init`, `karazhan status` (sources, counts, schema version, size, fingerprint and what is stale), `karazhan doctor` (integrity check, orphan rows, SQLite version and compile options, location checks) and `karazhan export` (one self-contained, compacted file: the supported way to copy a tower). Python API equivalents. The exit-code table. |
| 5 | The workflow file `workflows/schema-changes.md`, its routing row, docs and release-notes entry. |

Sign-off: the tower location, discovery and override order; the four tables' columns and keys; the migration
file naming; the fingerprint's fields; the design envelope and its reference hardware; the exit codes
(*confirmed 2026-11-25:* 0 success, 1 failure, 2 usage error, a distinct code for "tower needs migration"); the output of
`status` and `doctor`.

Confirmed at sign-off (owner, 2026-12-16):

- Layout and discovery as above: `.karazhan/` is `0700` and `tower.db` `0600` (best-effort on Windows,
  documented), and `.karazhan/.gitignore` holds `*`. `--tower DIR` and `KARAZHAN_TOWER` name the directory
  that holds `.karazhan/`; `--tower` is accepted on every command. An unknown configuration key is an error.
  One key, `[store] journal_mode` (`auto`, `wal`, `delete`; `KARAZHAN_JOURNAL_MODE`, no flag).
- Schema 1: `STRICT` tables `sources` (`id`, `name` unique, `kind`, `location` unique, `settings` JSON,
  `revision`, `revision_dirty`, `added_at`, `synced_at`), `documents` (`id`, `source_id` cascading, `path`,
  `content_hash`, `size`, `modified_ns`, `parser`, `parser_version`, `chunker_version`, `synced_at`; unique
  `source_id, path`), `passages` (`id`, `document_id` cascading, `ordinal`, `heading_path` JSON array,
  `start_line`, `end_line`, `text`, `content_hash`; unique `document_id, ordinal`) and `meta` (`key`,
  `value`). Application id `0x4B5A484E`; the schema version is `user_version`. UTC ISO 8601 times, SHA-256
  hex hashes. Later phases add columns and tables by migration.
- Migrations are `src/karazhan/_migrations/NNNN_snake_case.sql`, the number being the schema version after
  it, each in one `BEGIN IMMEDIATE` transaction that also sets `user_version`. A backup goes to
  `.karazhan/backups/tower-v{old}-{timestamp}.db` first and is never deleted automatically. A committed
  fixture tower per past schema version under `tests/fixtures/towers/`.
- The fingerprint is `meta.fingerprint`, JSON with `parsers`, `chunker`, `tokenizer`, `redaction` and
  `embedding`, empty until a phase builds one; a document is stale when its `parser_version` or
  `chunker_version` differs from the current code.
- Reference hardware for the design envelope: the GitHub-hosted `ubuntu-24.04` standard runner (4 vCPU,
  16 GB, SSD) on Python 3.11.
- Exit codes: 0 success, 1 failure, 2 usage error, 3 tower needs migration.
- Commands `init`, `status`, `doctor`, `export` as proposed, and `karazhan migrate` added (D1): every other
  command exits 3 on an older tower and names it. Each has `--json` with `schema_version`; `status` calls
  the tower's schema `tower_schema_version`. `export` uses `VACUUM INTO` and never overwrites a file.
- A write command holds an exclusive lock on `.karazhan/write.lock` for its whole run (D3); a second writer
  waits the busy timeout (5 s) and fails. Every write command ends with a checkpoint.
- Python API: `Tower.create`, `Tower.open` (same discovery), `status`, `doctor`, `export`, `migrate`,
  `close`, a context manager; frozen result dataclasses whose `to_dict()` is the `--json` output; errors
  `KarazhanError`, `TowerNotFoundError`, `TowerNeedsMigrationError`, `TowerBusyError`.
- Modules `_moroes.py` (the only one that runs SQL), `_tower.py`, `_errors.py`, `_migrations/`. The lint
  ban on `sqlite3` exempts `_moroes.py` and `tools/sqlite_info.py`; tests opt out per line. No banner.
- After the phase review (owner, 2026-12-16): the run-time dependency becomes `click>=8.2`; `export` is
  a read (no lock, no stamp, a `VACUUM INTO` snapshot); `migrate` also applies the configured journal mode
  to a current tower, and `doctor` warns when the two differ; `workflows/schema-changes.md` as shown.
- After the second review (owner, 2026-12-16): a rollback journal satisfies `journal_mode = "auto"`, so
  `auto` moves a tower out of write-ahead logging on a detected network drive but never back into it;
  the routing eval for a schema change expects the owner to be asked first.
- At the pull request's review (owner, 2026-12-16): the public details filled in during implementation
  stand: `Tower.path`, `DoctorReport.ok` and `DoctorCheck`, the `doctor` status `skip`, `doctor --verbose`,
  and the JSON fields of `init`, `status`, `export` and `migrate`, including `journal_switch`.

### Phase 4 — The Curator: ingestion

| Commit | Content |
|---|---|
| 1 | Source registry and the two v0.1 sources: a local directory and a git repository already cloned on disk (tracked files at the checked-out commit; the commit and a dirty-worktree flag are recorded). `karazhan source add / list / remove`. |
| 2 | Ignore rules, in the first sync and not later: `.gitignore` honoured, a `.karazhanignore` file, built-in exclusions (binary files, dependency and build directories, `.env`, key and certificate files), a size limit, and no symbolic link followed out of the source root. |
| 3 | Parser registry and the v0.1 parsers: Markdown, plain text, reStructuredText, HTML (main text, headings kept), and docstrings and comments of Python files through the standard library. Each returns a heading tree with line ranges. Encoding detection with a reported fallback. |
| 4 | Chunking: heading-aware passages with a size target and overlap, each carrying its heading path and line range; a passage never crosses a top-level heading and never splits a fenced code block, a table or a list item. The chunker has a version, recorded in the fingerprint. |
| 5 | `karazhan sync`: change detection by content hash at document and passage level. An unchanged document is not re-parsed; a renamed document is re-pointed; documents gone from the source are removed. Each document is written in one transaction, so an interrupted sync leaves a consistent tower and resumes. A summary of added, changed, renamed, removed and skipped. |
| 6 | Failure handling: an unreadable or oversized file is reported and skipped, never fatal; a `--dry-run` that writes nothing. Property tests: every passage's line range lies inside its document and reproduces its text; a second sync changes nothing. A test that kills a sync midway. |
| 7 | The workflow files `workflows/adding-a-source.md` and `workflows/adding-a-parser.md`, routing rows, docs and release-notes entry. |

Sign-off: the source and parser protocols, the file types and size limit, the built-in exclusion list, the
unit of the chunk size target (it must fit the embedding model's input limit chosen in Phase 8, so it is
provisional until then), the overlap, the passage identity across syncs, the `sync` summary layout.

Confirmed at sign-off (owner, 2026-12-16):

- No new dependency. Modules `_sources.py` (protocol, `SOURCES` registry, directory and git sources),
  `_ignore.py`, `_parsers/` (`PARSERS` registry, one module per parser), `_chunker.py`, `_curator.py` (the
  sync flow); SQL stays in `_moroes.py`.
- A source scans its root into files (relative POSIX path, size, modification time) after the ignore
  rules; a git source lists `git ls-files`, reads them from the working tree, and records `HEAD` and a
  dirty flag (`git status --porcelain --untracked-files=no`). `--kind auto` picks git at a worktree root.
- A parser returns a title and a flat list of blocks (kind, 1-based inclusive line range, text, heading
  path, level). Markdown, plain text and reStructuredText passages are their source lines verbatim; HTML and
  Python passages are the extracted text and cite their blocks' lines; for the three verbatim parsers,
  re-parsing a passage's line range reproduces its text. Parsers:
  markdown (`.md`, `.markdown`), text (`.txt`, `.text`), rst (`.rst`), html (`.html`, `.htm`), python
  (`.py`, `.pyi`), all on the standard library. Other suffixes are counted, not indexed.
- UTF-8 (byte-order mark removed), UTF-16 by its byte-order mark, then cp1252 and latin-1 as a reported
  fallback. A NUL byte in the first 8 KiB skips the file as binary. Size limit 1 MiB, set by
  `[sync] max_file_size` (bytes) or `KARAZHAN_MAX_FILE_SIZE`, no flag.
- Ignore rules: `.gitignore` at every level of a directory source (a git source uses git's tracked set),
  `.karazhanignore` at every level for both, a standard-library matcher tested against `git check-ignore`.
  Built-in exclusions, never re-included: the directories `.git`, `.hg`, `.svn`, `.karazhan`,
  `node_modules`, `bower_components`, `vendor`, `__pycache__`, `.venv`, `venv` and any directory holding
  `pyvenv.cfg`, `.tox`, `.nox`, `.mypy_cache`, `.pytest_cache`, `.ruff_cache`, `build`, `dist`, `_build`,
  `target`, `site-packages`, `*.egg-info`, `.next`, `.nuxt`, `htmlcov`, `.idea`, `.vscode`; the files
  `.env`, `.env.*`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.crt`, `*.cer`, `*.der`, `*.jks`, `*.keystore`,
  `*.kdbx`, `id_rsa`, `id_dsa`, `id_ecdsa`, `id_ed25519`, `.netrc`, `.pgpass`. Directory links are never
  followed; a file link only when it resolves inside the source root; a git source skips tracked links.
- Chunking in whitespace-separated words, provisional until Phase 8: target 200, cap 300, overlap up to 40
  words of whole trailing lines when a section is split. A passage never crosses a level 1 or 2 heading;
  smaller sections merge up to the target; a heading stays with the block after it; the heading path is
  the common prefix of the passage's blocks. A fence, table or list item over the cap is one oversized
  passage, counted. The fingerprint's `chunker` holds version, unit, target, max and overlap; `parsers`
  holds each parser's version.
- Identity: a document is `(source_id, path)`; size and modification time unchanged with current versions
  means not read; an equal content hash means not re-parsed; a removed path with the content hash of a new
  one in the same source is re-pointed. A passage is matched by `sha256(heading_path JSON + "\n" + text)`
  and keeps its row id. One transaction per document, then one for removals and the source's revision.
- Migration `0002_document_title.sql` adds `documents.title` (text, default `''`) and
  `documents.encoding` (text, default `'utf-8'`).
- Commands `karazhan source add PATH [--name] [--kind auto|directory|git]`, `source list`, `source remove
  NAME` (index rows only, no prompt), `karazhan sync [NAME ...] [--dry-run] [--verbose]`, each with
  `--tower` and `--json`; progress on standard error at a terminal only. Python API `Tower.add_source`,
  `Tower.sources`, `Tower.remove_source`, `Tower.sync`; `SourceInfo`, `SyncReport`, `SourceSync`,
  `SkippedFile`, `SourceNotFoundError`. The `sync` table (source, added, changed, renamed, removed,
  unchanged, skipped, passages, revision, and a total row) on standard output, each skipped file as one
  line on standard error, exit 0 with skips; `--json` with `schema_version`, per source the counts,
  `skipped` (`path`, `reason`: `too_large`, `unreadable`, `binary`, `symlink_outside`; `detail`),
  `ignored`, `fallback_encoding`, `oversized_passages`, and `totals`.
- During implementation (owner, 2026-12-16): the public details filled in stand: `SourceInfo` and the
  JSON of `source add`, `list` and `remove` (`location`, `documents`, `passages`, `added_at`, `synced_at`,
  `revision`, `revision_dirty`; `list` as `sources`), the `source` output lines, the `SyncReport` total
  properties and `SourceSync.to_dict`, the `sync` JSON's `dry_run`, per-source `name`, `kind`,
  `revision_dirty`, `unsupported` and `passages`, the skip lines and their details (sizes as `size_text`
  renders them, e.g. `1.0 MiB`), the `--verbose` line, `karazhan: dry run: nothing was written`, the
  no-sources message, the `max_file_size` errors, the progress line, and the skip detail `grew past the
  1.0 MiB limit since it was scanned`. Also confirmed: the module-map rows of `_sources.py`, `_ignore.py`,
  `_parsers/`, `_chunker.py` and `_curator.py`, the `registry` row of `checkers.md`,
  `workflows/adding-a-source.md` and `workflows/adding-a-parser.md` as drafted, and the two wording fixes
  the routing evals asked for (`AGENTS.md` principle 1, the `recipes.md` row of the skill), with the
  evals `route-new-parser` and `route-new-source-kind`.
- After the second phase review (owner, 2026-12-16): extracted text (HTML, Python) is cut at block
  boundaries, and a block still over the cap at word boundaries, each piece citing its block's lines, so
  such passages may cite the same lines; with no `<main>`, every top-level `<article>` is read; the
  built-in exclusions ignore case, the rules of ignore files do not. The messages filled in during the
  fixes stand as a group: the `source add` errors, `no source named …`, `cannot read the ignore file …`,
  the two git failure lines, `skipped[].path` as `""` for a whole source, the skip details `the file name
  is not valid UTF-8`, the operating system's reason for a folder that cannot be searched and `no longer
  the top of a git work tree`, and the Python parser's two warnings.
- At the pull request's review (owner, 2026-12-16): *Grep before coding* in the skill's `recipes.md` says
  to flag a conflicting pattern and stop only for an ask-first item, matching `AGENTS.md` principle 1. When
  a page tears its chrome, the root of the first reading that has text stands, so a torn menu after a
  skip link is indexed with the post rather than the post lost. A malformed-markup case found after this
  phase's last review goes to the known limitations in the pull request, not to another review round.

### Phase 5 — Maiden of Virtue: hygiene

Runs before anything is indexed or scored on purpose: redaction changes passage text, so it must be in place
before the first index and the first baseline exist.

| Commit | Content |
|---|---|
| 1 | Secret redaction at ingestion: text matching credential patterns from a maintained, versioned ruleset is replaced before it is stored, including multi-line private-key blocks. Redaction keeps the line count, so citations stay true. Matches are counted in the `sync` summary; the ruleset version is in the fingerprint. |
| 2 | `karazhan purge` (remove a source, a path or everything matching a pattern), which also clears the removed text from the file itself (deleted pages, the write-ahead log, later the search index and vectors), not only from query results. |
| 3 | The read-only guarantee towards sources, backed by a test that runs every command against a read-only source. |
| 4 | The threat model in `SECURITY.md`: the tower is a plaintext copy of what was indexed; redaction is best-effort pattern matching and not a security boundary; what `purge` does and does not guarantee. The "what Karazhan stores and what it never does" section of the README. Release-notes entry. |

Sign-off: the ruleset and where it comes from, the replacement text, whether an entropy rule is used (decided
on measured false positives over documentation text), the behaviour on a match (*confirmed 2026-11-25:*
redact and continue, not skip the file), the `purge` confirmation prompt.

Confirmed at sign-off (owner, 2026-12-16):

- Ruleset: the default config of gitleaks v8.30.1 (MIT, the version the pre-commit hook pins), vendored
  unchanged (sha256 `e163e53b9e7e8a8511e77271e2b323ed057759542a6d988258afe3a1fa329caf`) with its licence,
  read with `tomllib` on first use; no dependency, no download. RE2 syntax is translated (`(?i)` mid-pattern
  to a scoped group, `\z`, `[[:alnum:]]`) and every rule must compile; the path-only `pkcs12-file` is
  dropped. Karazhan's overlay, version 1: a strict private-key rule (`BEGIN … PRIVATE KEY` line, base64
  body lines, matching `END` line) replaces gitleaks'; an unquoted code identifier on the right of `=` is
  never a generic secret.
- Replacement: only the secret is replaced, by `[REDACTED:<rule-id>]`; a private-key block keeps its
  `BEGIN` and `END` lines, its first body line becomes the marker and the others empty. No newline is added
  or removed; the verbatim-parser property holds against the redacted text.
- Entropy: gitleaks' `generic-api-key` (entropy 3.5 and its stopwords) is used. Measured over 7,497 local
  files (2,988 documentation, 4,509 Python; 71.8 MB): 3 hits in documentation, all fake example passwords;
  26 in all with the identifier exception, about 7 of them clearly not secrets.
- On a match: redact and continue (*confirmed 2026-11-25*).
- Fingerprint `redaction` = `{"ruleset": "gitleaks-8.30.1", "karazhan": 1}`; migration `0003` adds
  `documents.redaction_version` (text, default `''`), a differing value makes the document stale;
  `PRAGMA secure_delete = ON` on every writing connection.
- `sync`: a `redacted` column (matches) between `skipped` and `passages`; JSON per source `redacted` and
  `redactions` (`path`, `rule`, `line`; never the secret), `totals.redacted`; `SourceSync.redacted`,
  `SourceSync.redactions`, `SyncReport.redacted`; with `--verbose`, `karazhan: redacted N in PATH (rules)`
  on standard error.
- `karazhan purge (--source NAME | --path GLOB [--source NAME] | --text TEXT) [--yes] [--dry-run]` with
  `--tower` and `--json`: a source, documents by `fnmatch` on the relative POSIX path, or every whole
  document with a passage containing the literal text; then a `TRUNCATE` checkpoint and `VACUUM`. Output
  `purged N documents (M passages) from K source(s)`; for a path or text purge a standard-error note that
  the next sync indexes the files again unless they are ignored. `Tower.purge(*, source=None, path=None,
  text=None, dry_run=False) -> PurgeReport` (in `__all__`; `to_dict`: `schema_version`, `dry_run`,
  `documents` of `source` and `path`, `passages`). A text purge does not stick; extra redaction patterns
  are a v0.2 candidate.
- Prompt on standard error: `karazhan: purge N documents (M passages) from source "NAME"? This cannot be
  undone. [y/N]:`; `--yes` skips it; without a terminal and without `--yes`, exit 1 with `karazhan: purge
  needs --yes when not run at a terminal`; `--dry-run` lists and writes nothing; the Python API never asks.
- Test secrets are assembled at run time, so `.gitleaks.toml` is unchanged. The read-only test also patches
  the operating system's write calls so it runs as root. Review stops at a round with no important
  finding, at most four rounds on the rule translation; what remains goes to the pull request's known
  limitations.
- During implementation (owner, 2026-12-17): `.pre-commit-config.yaml` excludes `src/karazhan/_redaction/`
  from `end-of-file-fixer`, so the vendored file stays byte-for-byte upstream; `Redaction` (`path`, `rule`,
  `line`) is exported; the verbose line names the source, `karazhan: redacted N in SOURCE/PATH (rules)`;
  the module-map rows of `_maiden.py` and `_redaction/` and the staleness sentence of
  `workflows/adding-a-parser.md` stand.
- After the first review (owner, 2026-12-17): the private-key rule also takes a shorter last body line and
  a PGP checksum line after at least one full line, and a key written on one line with `\n` escapes; the
  identifier exception holds only after `=` and only for a value containing `_` or `.`; a value at the
  entropy threshold is not a secret, as in gitleaks; the rules' path conditions are honoured; the overlay
  stays version 1, pinned by a test. After a purge, when backups exist: `karazhan: N backups in
  .karazhan/backups/ predate this purge and may still hold the removed text`. The purge details filled in
  stand: `purged`/`would purge N documents (M passages) from K sources` (singular for 1), the dry run's
  `SOURCE/PATH` lines, `karazhan: purge cancelled; nothing was removed`, the three usage errors,
  `--source` narrowing `--text`, the JSON `sources` list, `PurgedDocument` exported, the re-check under the
  lock (`karazhan: the tower changed while waiting for the answer; nothing was purged, run it again`) and
  the error when a reader blocks the scrub.
- After the fixes (owner, 2026-12-17): gitleaks' global path allowlist is not applied, so every indexed
  file is redacted; the singular note `karazhan: 1 backup in .karazhan/backups/ predates this purge and may
  still hold the removed text`; a private-key block's first line after `BEGIN`, header or not, becomes the
  marker; a closing quote or delimiter after a secret stays outside the marker.
- After the phase review (owner, 2026-12-17): the private-key rule takes any text before `-----BEGIN` on its
  line, and body lines with a short prefix (whitespace, `#`, `//`, `--`, `;`, `>`, `*`, a quote) and suffix
  (`\n`, a closing quote, `+`, `,`); it still needs base64 body lines, is re-measured on the sign-off corpus
  (every real key file found, no code that only quotes the headers), and stays overlay version 1.
  The lesson from the click 8.2 prompt bug goes into `qa-and-ci.md`: a change that calls a dependency API
  the code did not use before runs the suite at the lowest supported versions before review.
- After the second phase review (owner, 2026-12-17): a renamed document is read again, so path-conditioned
  rules see its new path (its passages keep their rows by content hash); the one-line private-key rule also
  takes `\/` escapes, and `SECURITY.md` lists the shapes still missed. The command line's private purge
  re-check and backups count stay private until Phase 10 decides their public shape; early Python 3.11
  patch releases and the timing tests' limits go to the pull request's known limitations.
- After the last review round (owner, 2026-12-17): the translator joins the nested lazy leads of five rules
  and rewrites the two `curl` rules to break lines only at `\n` and start at the word; when a lone `\r`
  breaks lines after the `curl` line and two headers are in reach, the first header's token is redacted
  where gitleaks takes the second, a known limitation pinned by a test. `nuget-config-password` stays slow
  on a crafted line (it runs on no v0.1 file type), a known limitation. Step 8 of
  `workflows/adding-a-parser.md` (a path-conditioned rule starts to run when a parser adds its suffix)
  stands, as does `karazhan: the source name is not valid UTF-8; choose another with --name`.

### Phase 6 — Attumen: lexical search

The tokenizer and the column weights shipped here are provisional: Phase 7 sweeps them with evidence.

| Commit | Content |
|---|---|
| 1 | The FTS5 index over passages (text, heading path, document title, file path), kept in step by `sync` in the same transaction; the tokenizer configuration recorded in the fingerprint; migration. |
| 2 | Query building: a natural-language question must not need every word in one passage. Terms are combined so that ranking, not exclusion, decides (*confirmed 2026-11-25:* all terms first, any term as the fallback); quoted phrases and prefixes are honoured only when typed; user input is escaped so it can never break the query syntax, with a property test over arbitrary input. BM25 ranking with column weights. |
| 3 | The result model shared by every later phase: passage text, score, source, document path, heading path, line range, and the version of the content (content hash, sync time, the commit for a git source), so a surface can say "the source changed since the last sync". Filters by source, path glob and file type. |
| 4 | `karazhan search "<query>"` with `--limit`, the filters and `--json`; the Python API `Tower.search`. Human output shows the snippet with its citation. Banner and progress on standard error only. |
| 5 | The latency check: a generated 100,000-passage tower, checked in CI against the envelope with a loose margin. Docs and release-notes entry. After the merge the owner tags `v0.1.0a1` (O3). |

Sign-off: the provisional tokenizer and column weights; the query-building rule; the result
model's fields and the citation format (ask-first from here on); the `search` flags and both output layouts.

Confirmed at sign-off (owner, 2026-12-17):

- Index: migration `0004` adds a regular FTS5 table `passages_fts(text, heading_path, title, path)` keyed
  by the passage id, filled from the passages already stored and kept in step by triggers on passage insert
  and delete and on a document's `path` or `title` change. It indexes the stored, redacted text. A regular
  table, not external content: a cascade deletes the document before its passages, so a trigger could not
  give the old values an external-content delete needs (medium-high confidence).
- Tokenizer, provisional: `porter unicode61 remove_diacritics 2`; fingerprint `"tokenizer": {"tokenize":
  "porter unicode61 remove_diacritics 2"}`, filled in by `sync` and pinned to the migration by a test. A
  tokenizer change ships as a migration that rebuilds the index and makes no document stale. Column
  weights, provisional and query-time: text 1.0, heading path 2.0, title 2.0, path 1.0.
- `purge` runs FTS5 `optimize` before its `VACUUM`, so the index forgets removed passages; FTS5's
  `secure-delete` needs SQLite 3.42 and is not used. A sync that changes a passage leaves its old terms in
  the index until a merge or a purge, which `SECURITY.md` states.
- Query building: a pair of `"` makes a phrase, an unpaired `"` is ignored; a word ending in `*` is a
  prefix; every term or phrase is an FTS5 string with `"` doubled, so no input is syntax; a word with no
  letter or digit is dropped; duplicates collapse; the first 32 terms are used; no term, no results. All
  terms first; when that finds fewer than the limit and there are two terms or more, any term fills the
  rest, leaving out a term found in more than half the passages unless every term is (BM25 gives such a
  term no weight; measured 158 ms at p95 without the rule, 37 ms with it). The order is the contract;
  `score` is the negated BM25, comparable within one query only.
- Result model: `SearchResult` (in `__all__`) with `source`, `path`, `title`, `heading_path`, `start_line`,
  `end_line`, `text`, `snippet` (FTS5 `snippet()`, about 24 tokens, `...` at a cut, no markers), `score`,
  `content_hash`, `synced_at` (the document's), `revision`, `revision_dirty`, and the property `citation`:
  `SOURCE/PATH:START-END`, or `SOURCE/PATH:N` for one line. Filters by source, path glob (`fnmatch` on the
  relative path) and file type (the parser names), each repeatable: OR within one, AND across them; an
  unknown source is an error.
- `karazhan search QUERY [-n/--limit N] [--source NAME]... [--path GLOB]... [--type TYPE]...` with
  `--tower` and `--json`; `--limit` defaults to 10, at least 1. `Tower.search(query, *, limit=10,
  sources=None, paths=None, types=None) -> list[SearchResult]`, each filter a string or a sequence of them.
  Human output: per result the citation and the heading path joined by ` > `, then the snippet indented by
  two spaces, a blank line between results. No match: nothing on standard output, `karazhan: no passage
  matches "QUERY"` on standard error, exit 0. Banner at a terminal only, on standard error: `Attumen found N
  passages in T ms`. JSON: `schema_version`, `query`, `results` with `citation` and every field above.
- Latency: `tests/test_latency.py` builds a seeded 100,000-passage tower through Moroes, warms up with 20
  queries and times 200; it fails above 200 ms at p95 and runs only with `KARAZHAN_LATENCY=1`, in a new CI
  job `ci-latency` (Linux, one Python) that `CI gate` needs.
- The module-map row of `_attumen.py` is a guidance change; the owner allows running the guidance evals as
  a multi-agent workflow. No dependency, no download. Review stops at a round with no important finding, at
  most four rounds on the query builder; what remains goes to the pull request's known limitations.
- During implementation (owner, 2026-12-17): an unknown type in the Python API raises `KarazhanError`
  (`no file type named 'docx'; the types are html, markdown, python, rst, text`); `limit` below 1 raises
  `ValueError("limit must be at least 1")`, above `2**63 - 1` `ValueError("limit must be at most
  9223372036854775807")`, and `--limit` takes the same range; an empty filter is no filter; a quote ends a
  word, a pair of quotes around no token is dropped, a phrase's spaces collapse, `a*b` is a plain term,
  `foo` and `"foo"` are one term and `foo*` another; a lone surrogate or NUL reads as a space; a path glob
  that is not UTF-8 matches nothing; the help texts stand; the common-term count is over the whole tower;
  a snippet may repeat the passage's heading line. No banner when nothing matches. Search ranks and cuts
  in the index before joining the fields (p95 146 ms to about 70 ms on the generated tower).
- After the first review (owner, 2026-12-17): a character the console cannot encode is written as an
  escape (`\u65e5`) by every command; search's human output and the shared message helper spell out
  control characters (`\x1b`); `SECURITY.md` says `source remove` leaves terms in the index until a
  purge; the line on the index triggers in `workflows/schema-changes.md`. Known limitations of the pull
  request: the latency of filtered queries and of queries whose every term is common, the question kind's
  own p95 above 100 ms while the blended p95 passes, and a few code points that Python and SQLite class
  differently.
- After the second review (owner, 2026-12-17): a query uses at most 32 words in all, a word being a run of
  letters and digits (`parse_config` is two), replacing the cap of 32 terms; the term that passes the cap is
  cut after its last word within it and loses a prefix `*`, the terms after it are dropped (a 2,000-word
  phrase took 3.3 s). `purge` merges the index inside its delete transaction, so a refused merge purges
  nothing; each search reads one snapshot. Known limitations: a heading with a tab or newline indexes a
  glued word, duplicate terms collapse by `casefold`, bidirectional controls are not escaped.
- After the third review (owner, 2026-12-17): the cap counts words as the index's tokenizer reads them
  (SQLite decides which characters are letters and digits; Python's tables let a crafted query past the
  cap). The texts stand: `another process is using the tower, so nothing was purged; try again when it
  finishes`; the `search` help line `A QUERY that starts with - needs -- before it: karazhan search --
  "-the".`; the README's sentences on `source remove`, purge and the cap; `TypeError("limit must be an
  int")` from `Tower.search`.
- After the fourth review (owner, 2026-12-17): review stops here, as agreed. Two prefix findings are known
  limitations for Phase 7's sweep: a short prefix is expanded over every word it starts (`b*` took about 2 s
  on the reviewer's 100,000-passage tower; a prefix index on 1 to 3 letters tripled the index, 62 MB to
  197 MB, on the generated one), and a prefix matches English stems, so `authenticat*` finds nothing; the
  README says both, and the latency check reports a short prefix without asserting it. An export after
  `source remove` copies the terms it left, as `SECURITY.md` says.

### Phase 6.1 — Corrections after the review

A review of Phases 1 to 6 on 2026-12-23 found gaps to close before Phase 7 takes its baseline. No
migration and no new dependency.

| Commit | Content |
|---|---|
| 1 | This file: the phase, its commits and its decisions. |
| 2 | `karazhan purge --text` also matches document titles and headings. |
| 3 | Markdown front matter is indexed, so it is searchable. |
| 4 | `doctor` checks the search index, and `karazhan reindex` rebuilds it. |
| 5 | `karazhan source move`, a failing exit code for a source that could not be read, and a warning for overlapping sources. |
| 6 | Documentation: restoring an export, and what the Python parser does not read. |

Confirmed at sign-off (owner, 2026-12-23):

- A text purge matches passage text, document titles and headings, not file paths (`--path` does that); a
  document that names no title has its file name as title, so that matches too.
- Markdown front matter is indexed whole, as ordinary text, a passage citing its lines; the Markdown parser
  becomes version 2, so every Markdown document is stale until the next sync.
- `doctor` gains an `index` check and stays read-only; `karazhan reindex` (`Tower.reindex`) rebuilds the
  index.
- `karazhan source move NAME PATH` (`Tower.move_source`) changes the stored location only; it names
  `sync --dry-run` as the way to see what the next sync would do.
- `sync` exits 1 when a whole source could not be read, after syncing the others.
- Adding or moving a source so that it overlaps another warns and does not refuse.
- The alpha `v0.1.0a1` (O3) is tagged after this phase.
- The built-in exclusions stay as they are (they drop none of the 1,413 readable tracked files of ten
  repositories measured), and restoring an export needs no command, only documentation.

During implementation (2026-12-23), for the owner to confirm at the pull request:

- `SyncReport.ok`, on the Python API only and not in `--json`: false when a whole source was not read.
- The `index` check says `every passage is in the search index`, or what is wrong (`the search index is
  damaged`, passages missing or different, rows with no passage) followed by `run "karazhan reindex"`.
- `reindex` prints `rebuilt the search index of N passages`; when the index cannot be rebuilt in the file,
  its error says to create a new tower, add the sources and sync.
- `source move` prints `moved source NAME to PATH`, with the `sync --dry-run` note on standard error, and
  refuses a path that is missing, not a directory, not UTF-8, another source's or unfit for the source's
  kind, and a name that is not registered.
- For each source skipped as a whole, `sync` prints `if the folder of NAME moved, run "karazhan source move
  NAME PATH"`.
- A moved source is compared by content at the next sync.
- Known limitation, left for Phase 7's chunking evidence: short front matter before a first section of
  level 3 or deeper joins that section's passage, which then has no heading path, as with any opening
  paragraph.

### Phase 7 — Chess Event: evaluation

Built before the vector and hybrid phases on purpose: Attumen's scores become the baseline that Shade of Aran
and Medivh must beat.

| Commit | Content |
|---|---|
| 1 | The bundled evaluation set under `tests/`, excluded from the published package: a permissively licensed document set and golden questions with the passages that answer them, in strata (exact identifier or keyword, natural-language question, paraphrase with no shared words, answer spread over several passages, no answer in the corpus). `THIRD_PARTY_NOTICES.md` records its licence. |
| 2 | Metrics: recall at k, mean reciprocal rank, nDCG at k, per question, per stratum and aggregated; a retriever protocol so any search mode can be scored. A comparison reports paired per-question differences with a bootstrap confidence interval. |
| 3 | `karazhan eval` against the bundled set, a user's own golden file (documented format), or a public benchmark set fetched by an explicit `karazhan eval pull` and never bundled. Every score carries the set's version and the tower's fingerprint. A table and `--json`. |
| 4 | The offline regression gate: the committed baseline, and a step in `tools/verify.py` that fails when a mode is significantly worse than its baseline, not on a raw difference. |
| 5 | The lexical sweep: tokenizer options, an indexed column of split identifier parts, column weights and the query-building variants, scored on the bundled set and on a held-out public set; the defaults of Phase 6 are confirmed or changed on that evidence. |
| 6 | The workflow file `workflows/retrieval-changes.md`, its routing row, hard rule 6 and the pull request template's Retrieval scores section made binding, docs and release-notes entry. |

Sign-off: the corpus and its licence; the size of the golden set (*confirmed 2026-11-25:* a few hundred questions) and
who writes it (questions drafted by a language model are reviewed by a person, and a subset shares no wording
with its passage); the metrics and the values of k; the significance rule; the held-out public sets; the
golden-file format.

Decided under the delegation (2026-12-31):

- Corpus: 253 documents (3,156 passages) of the documentation of pytest, Flask, Jinja, Click, attrs, Trio,
  Starlette, structlog (MIT or BSD-3-Clause) and SQLite (public domain), and nine source modules of Click, in
  Markdown, reStructuredText, HTML and Python, unchanged, under `tests/evaluation/corpus/`, each project with
  its licence (SQLite needs none); in neither the wheel nor the sdist. The secret scan, the hooks, lint and
  types leave that folder alone.
- Golden set: 300 questions, 60 in each of five strata (`exact`, `question`, `paraphrase`, `spread`, `none`),
  drafted by a language model, each verified by a second agent that looked for the answer on its own; a
  paraphrase shares no stemmed content word with the passages that answer it, checked by a script that is not
  in the repository, against its own list of function words. With the shipped `STOP_WORDS` instead, 20 of the
  60 share a stem, mostly of function words.
- Golden file: JSON Lines with `id`, `question`, `stratum` and `answers` (`path`, and optionally `source`,
  `lines` and `grade`). An answer is a line range, not a passage, so it outlives a change of the chunker. A
  set is a folder of `set.json`, `questions.jsonl` and `corpus/`, scored in a throwaway tower.
- Metrics: recall at 5 and 10, mean reciprocal rank and nDCG at 10. An answer counts once, at the first passage
  that overlaps it. A question with no answer in the corpus is left out of them; how many found nothing is
  reported.
- Significance: a 95 % percentile bootstrap interval of the mean paired difference, 10,000 resamples, fixed
  seed. Worse means that the whole interval is below zero. The gate holds a mode's overall nDCG at 10 and
  recall at 10; the strata are shown, not gated.
- Held-out sets: SciFact and NFCorpus in the BEIR packaging, pinned by checksum, fetched only by
  `karazhan eval pull`. Their scores are not comparable with published ones, which rank whole documents.
- `karazhan eval --golden FILE` scores the user's own tower and `karazhan eval --set SET` a self-contained set;
  `--baseline REPORT` compares with an earlier `--json` report. Python: `Tower.evaluate`, `evaluate_set`,
  `pull_benchmark`, `compare` and their result classes. Downloads go to the user's cache folder,
  `KARAZHAN_CACHE` when set.
- No new dependency.
- The lexical sweep (2026-12-31), nDCG at 10 as before → after and the interval of the difference. Every row
  is compared with the Phase 6 default (0.619 / 0.686 / 0.306), before the stop words were adopted and before
  Click's `parser.py` left the corpus:

  | Change | Bundled | SciFact | NFCorpus | Decision |
  |---|---|---|---|---|
  | English stop words left out of the any-term step | 0.619 → 0.635 [+0.002, +0.031] | 0.686 → 0.687 [−0.003, +0.005] | 0.306 → 0.313 [+0.003, +0.011] | adopted |
  | No stemmer (`unicode61`) | 0.597 [−0.040, −0.006] | 0.666 [−0.038, −0.002] | 0.286 [−0.030, −0.010] | worse |
  | A term in over 20 % of the passages left out | 0.611 [−0.017, −0.000] | 0.684 [−0.010, +0.005] | 0.303 [−0.007, −0.000] | worse |
  | Any term only, no all-terms step | 0.618 [−0.003, +0.000] | 0.688 [+0.000, +0.006] | 0.306 [−0.002, +0.001] | no difference |
  | A column of split identifier parts | 0.619 [−0.002, +0.002] | 0.689 [−0.000, +0.008] | 0.306 [−0.001, +0.000] | no difference |
  | `_` kept inside a token | 0.621 [−0.005, +0.010] | 0.686 [0, 0] | 0.306 [0, 0] | no difference |
  | Every column weighted 1 | 0.622 [−0.001, +0.008] | 0.686 [−0.003, +0.005] | 0.311 [+0.001, +0.008] | no difference on the bundled set |

  The tokenizer and the column weights (1, 2, 2, 1) of Phase 6 are therefore confirmed, with no migration. A
  trigram tokenizer (bundled set only) scored 0.569. The two prefix limitations of Phase 6 stand: the golden set holds no prefix query.
- The passages of short front matter (Phase 6.1's known limitation) are left to Phase 8, which confirms the chunk
  sizes against the embedding model.

### Phase 8 — Shade of Aran: embeddings and vector search

| Commit | Content |
|---|---|
| 1 | The embedder protocol and registry, with separate entry points for queries and for documents, because many models need a different prefix for each and a mix-up fails silently. A deterministic hashing embedder used by the test suite, so tests stay offline and reproducible. |
| 2 | The default local embedder as the optional extra `karazhan[embeddings]`. `karazhan model pull` downloads it explicitly, at a pinned revision, verified by checksum; nothing downloads implicitly. |
| 3 | What is embedded: document title, heading path and passage text together, so a passage carries its context. Passages longer than the model's input limit are counted and reported, never silently truncated. |
| 4 | Vector storage in the tower, in a layout that loads fast from one file, normalised at write time, tagged with the full model fingerprint. `sync` embeds only new or changed passages, in resumable batches; a fingerprint change marks vectors stale and `karazhan sync --reembed` rebuilds them. A long-lived process keeps the vectors in memory and reloads when the tower changes. |
| 5 | Exact cosine search over the stored vectors; `karazhan search --mode vector`; the Python API. Without the extra, lexical search keeps working, with one clear message. |
| 6 | The real-model evaluation job (O4): scores for the vector mode against the lexical baseline on the bundled and the held-out sets, recorded in the docs. The cold-start and indexing-throughput targets of the envelope are set from measurement. Docs and release-notes entry. |

Sign-off: the default model, chosen by Chess Event scores on the bundled and held-out sets among current
small CPU models, with its size, input limit, languages (O5), prefixes and the licence of its weights (the
session surveys the current options); its runtime (*confirmed 2026-11-25:* ONNX on the CPU, no PyTorch
dependency); the vector storage (*confirmed 2026-11-25:* float32 and exact search with `numpy`, no
approximate index in v0.1; packing and optional quantisation *confirmed 2026-11-25* as the direction, their form shown at sign-off); batch size; the chunk size target
of Phase 4 confirmed against the model's input limit.

Decided under the delegation (2026-12-31):

- Default model: `granite-embedding-small-english-r2` (IBM, Apache-2.0, English, 47M parameters, 384 dimensions,
  no prefixes), in the int8 ONNX conversion of `onnx-community`, about 55 MB, pinned by revision, size and SHA-256.
  Input limit 2,048 tokens of the 8,192 it takes; no passage of the three sets is longer. nDCG at 10 of vector
  search alone, among small CPU models with an open licence (int8 where named, else float32):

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

  All read 512 tokens there (all-MiniLM-L6-v2 256). Only the best and the fastest went on to the held-out sets. Against
  mdbr-leaf-ir the chosen model is better on the bundled set [+0.014, +0.083] and SciFact [+0.009, +0.063] and no
  different on NFCorpus [−0.022, +0.009]. It indexes at about a third of its speed (28 against 87 passages a second
  on four cores), which a tower pays once.
- Vector search as shipped, against lexical search, by `karazhan eval` (nDCG at 10 and recall at 10, with the interval):

  | Set | nDCG at 10 | Recall at 10 |
  |---|---|---|
  | Bundled | 0.635 → 0.652 [−0.029, +0.064] | 0.702 → 0.764 [+0.011, +0.114] |
  | SciFact | 0.687 → 0.741 [+0.016, +0.091] | 0.818 → 0.865 [+0.004, +0.089] |
  | NFCorpus | 0.313 → 0.344 [+0.011, +0.052] | 0.148 → 0.168 [+0.008, +0.033] |

  On the bundled set it gains on paraphrases (0.000 → 0.290) and loses on exact identifiers (0.939 → 0.782
  [−0.253, −0.068]), which is what Phase 9's fusion is for.
- Languages (O5): English. Another language is found by its words only.
- Runtime: `onnxruntime` and `numpy`, the two packages of the extra `karazhan[embeddings]`. The tokenizer is the project's
  own, on the standard library: it gives the reference's tokens on all 14,223 texts of the three sets, and the `tokenizers`
  package would bring `huggingface-hub`, a network library. `onnxruntime` has no wheel for Intel macOS or musl Linux.
- One text runs at a time: the int8 weights make a vector depend on the texts batched with it, and a batch was no faster.
- What is embedded: the document's own title, the heading path and the text, against the text alone 0.630 → 0.653
  [+0.002, +0.044] on the bundled set. A title that is only the file name is left out, so a rename costs nothing.
- Chunk sizes confirmed at 200, 300 and 40 words. On the bundled set with the default model, 140 words scored
  0.632 [−0.045, +0.003] and 300 words 0.650 [−0.025, +0.020] against 0.653. Neither is better, so neither went on to the
  held-out sets.
- The passages of short front matter stay as they are: no document of the bundled corpus has front matter, so there is no
  evidence to change them on.
- Storage: migration `0005`, one row per passage with its float32 vector. 100,000 vectors load in 0.25 s and are searched
  in 20 ms, so there is no packed layout and no quantisation. A tower holds the vectors of one model, named in its
  fingerprint; `sync --reembed` replaces them. A batch is 32 passages, one transaction.
- The envelope's two open targets, from measurement on its reference hardware by `retrieval.yml` (2026-12-31): the 3,156
  passages of the bundled corpus were embedded in 130 s, 24 a second, so 15 a second is the target and a full
  tower takes over an hour, once. A one-shot vector search of that corpus took 0.53 to 0.57 s, a lexical one 0.11 s.
  At 100,000 passages `ci-latency` loads the vectors in 0.34 s and searches them in 10 ms at p95; the whole command was
  timed at that size on the development machine only, 1.0 s, so 2 s is the target.
- `[embedding] model` (`auto`, `none` or a name; `KARAZHAN_EMBEDDING_MODEL`, no flag). `auto` embeds once the extra is installed
  and the model pulled, and says nothing before.
- `karazhan model pull`, `karazhan search --mode lexical|vector` and `karazhan eval --mode` with their Python forms. Lexical stays
  the default mode until Phase 9 fuses the two.
- The offline gate scores the vector mode with the hashing embedder, which guards the plumbing, the chunker and what is
  embedded. The real model is scored by `retrieval.yml`, weekly and on the label `real-model`; it reports and does not gate.

### Phase 9 — Medivh: the query engine

The lead feature: one question in, the best cited passages out.

| Commit | Content |
|---|---|
| 1 | Hybrid retrieval: Attumen and Shade of Aran run on the same query and their rankings are fused (*confirmed 2026-11-25:* reciprocal rank fusion, with its standard constant and equal weights). Hybrid is the default mode when vectors exist; lexical is the fallback, also when one side returns nothing. |
| 2 | Result shaping: near-duplicate passages collapsed, adjacent passages of one document merged, a cap per document so one file cannot fill the list. |
| 3 | Context assembly: the top passages within a size budget, each with its citation, in the human layout, as `--json` and as prompt-ready Markdown. The Python API equivalent. |
| 4 | A reranker protocol behind the same registry pattern, with no reranking model bundled. |
| 5 | Chess Event scores for hybrid against both single modes on the bundled and the held-out sets; the committed baseline moves to hybrid. Docs and release-notes entry. |

Sign-off: the candidate depth per retriever; the duplicate and merge rules; the default budget and
per-document cap; the minimum hybrid scores to ship; and the shape of the command (*confirmed 2026-11-25:* one `search`
command that shapes and budgets by default, with no separate `ask`, since nothing is answered until
Nightbane exists and two near-identical tools make an agent choose badly). A fusion constant or weight
changes only with held-out evidence.

Decided under the delegation (2026-12-31), from a sweep over the shipped passages and vectors of the three sets:

- Fusion: reciprocal rank fusion with the constant 60 and equal weights, as confirmed. A constant of 5 gained a
  little nDCG at 10 on the bundled set (+0.009 [+0.004, +0.016]) and SciFact (+0.009 [+0.003, +0.016]), both significant, nothing
  on NFCorpus and no recall at 10 on any set. By the rule for defaults it could replace 60; the confirmed standard constant
  stays, as the gain is small, and the owner may revisit it. For the weights, 1.5 or 2 for either side were no better
  on the bundled set and worse on NFCorpus.
- Candidate depth: 20 passages a side, or twice the limit when that is more. Against 50, 20 is better on the bundled set
  (nDCG at 10 0.679 → 0.699 [+0.011, +0.029]) and no different on the held-out sets: deep lexical candidates share only some
  words with the question and push down what vector search alone finds.
- Modes: `auto`, `hybrid`, `lexical` and `vector`, for `search` and `eval`, `auto` by default. `auto` is hybrid when the
  tower's vectors can be used, else lexical: silently when the tower has no vectors or the model is `none`, with one
  warning that names the remedy when it has vectors that cannot be used. The other modes run as named or fail.
- Result shaping, in every mode: a passage whose three-word sequences are 90 % those of a better one (Jaccard) is
  collapsed into it and cited in `duplicates`; neighbouring passages of a document are merged, three at most, under the
  headings they share; a document fills at most three results, unless the others do not fill the list. A copy
  elsewhere of a passage that the cap keeps out takes its place.
- What merging changes, nDCG at 10 and recall at 10 of hybrid search without → with it: in the sweep, bundled 0.688 → 0.740 and
  0.786 → 0.818, SciFact 0.739 → 0.743 and 0.882 → 0.887, NFCorpus 0.357 → 0.371 and 0.175 → 0.180. Part of the gain in nDCG
  is that a merged passage finds several answers at one rank; the gain in recall is not. A cap of two results a document costs
  recall on the bundled set [−0.032, −0.006], five is no different from three.
- Budget: 3,000 words of passage text (`--budget`, `budget=`), about 4,000 to 5,000 tokens. Ten results rarely reach it (4 of
  about 3,000 in the bundled set were left out). A passage that does not fit is left out whole and its citation reported, never cut;
  the best one always stays.
- `Tower.search` returns `SearchResults`: a sequence of `SearchResult` with the mode that ran, `to_dict()` (`--json`) and
  `to_markdown()` (`--markdown`), whose passages are fenced and introduced as quoted text, not instructions.
- Reranker: the `Reranker` protocol and the `RERANKERS` registry, chosen by `[search] reranker` (`none` by default;
  `KARAZHAN_RERANKER`, no flag). The one entry is `overlap`, a stand-in for the tests, as `hashing` is for embedders.
- To ship as the default, hybrid search must beat lexical search significantly in nDCG at 10 and recall at 10 on all
  three sets, be significantly worse than vector search on none, and not lose the exact identifiers.
- As shipped, by `karazhan eval` with the default model (nDCG at 10 and recall at 10, with the interval), all conditions are met.
  Every mode is shaped, so each comparison is of like with like; the last rows are what a user of the default search gains
  over Phase 8's.

  | Set | Hybrid against | nDCG at 10 | Recall at 10 |
  |---|---|---|---|
  | Bundled | lexical | 0.673 → 0.741 [+0.043, +0.094] | 0.711 → 0.819 [+0.073, +0.145] |
  | Bundled | vector | 0.703 → 0.741 [+0.007, +0.068] | 0.788 → 0.819 [−0.003, +0.066] |
  | SciFact | lexical | 0.689 → 0.743 [+0.031, +0.076] | 0.822 → 0.887 [+0.035, +0.097] |
  | SciFact | vector | 0.747 → 0.743 [−0.026, +0.018] | 0.874 → 0.887 [−0.012, +0.040] |
  | NFCorpus | lexical | 0.323 → 0.371 [+0.034, +0.062] | 0.152 → 0.180 [+0.016, +0.040] |
  | NFCorpus | vector | 0.360 → 0.371 [+0.000, +0.023] | 0.175 → 0.180 [−0.001, +0.011] |
  | Bundled | Phase 8's default | 0.635 → 0.741 [+0.079, +0.134] | 0.702 → 0.819 [+0.082, +0.156] |
  | SciFact | Phase 8's default | 0.687 → 0.743 [+0.033, +0.079] | 0.818 → 0.887 [+0.038, +0.101] |
  | NFCorpus | Phase 8's default | 0.313 → 0.371 [+0.044, +0.073] | 0.148 → 0.180 [+0.021, +0.044] |

  By stratum of the bundled set, against lexical search: exact identifiers 0.953 → 0.949 (no significant change), paraphrases
  0.000 → 0.185. Against vector search it is better on every stratum but the paraphrases, 0.324 → 0.185 [−0.183, −0.098]:
  a question that shares no word with its answer does best with `--mode vector`. No weight tried mended that
  without a loss elsewhere.
- The committed baseline is one per mode, hybrid included; lexical and vector keep theirs, since hybrid is made of them.

### Phase 10 — Netherspite: the MCP server

| Commit | Content |
|---|---|
| 1 | `karazhan serve` over stdio as the optional extra `karazhan[mcp]`, on the official MCP Python SDK. Read-only by construction: the connection cannot write, and the server sees later syncs. Standard output is the protocol channel and carries nothing else. |
| 2 | Tools on the existing engine: search, read a document section, list sources. Each is annotated as read-only, declares an output schema and returns typed fields (citation fields are fields, not prose) with a text fallback, under a size cap, with clear results for "no hits", "no vectors" and "stale index". |
| 3 | Safety: the section-read tool serves only text stored in the tower, addressed by passage or document id; it never opens a path from disk. Retrieved text never appears in a tool description, and each description says that passage content is untrusted document text. Tests for both, and a test of a sync running during serve. The threat model in `SECURITY.md` gains the agent-facing part: a passage can carry instructions aimed at the agent that reads it, which Karazhan can label but not remove. |
| 4 | Tests driving the server through an in-process client; a documented set-up for Claude Code and other MCP clients. |
| 5 | The workflow file `workflows/adding-an-mcp-tool.md`, its routing row, hard rule 9 extended to the server, docs and release-notes entry. |

Sign-off: the protocol revision targeted and the SDK major (on 2026-11-25 the `mcp` package on PyPI is at
2.3.0, after a breaking 2.0; the session confirms the current state); the tool names, descriptions,
annotations and schemas (ask-first from here on); the result size cap; whether `sync` is exposed as a tool
(*confirmed 2026-11-25:* no, the server stays read-only).

Decided under the delegation (2027-01-01), from the SDK's source and from experiments with it:

- Protocol and SDK: revision 2026-07-28, the current one, and through the SDK every earlier one (2024-11-05 to 2025-11-25),
  as a client of either era connects. `karazhan[mcp]` is `mcp>=2.4,<3` (MIT; 2.4.1 is of 2026-12-23): 2.4 is the first that leaves logging
  alone, and a major of the SDK has broken its servers once, so this is the one run-time dependency with an upper bound.
  The import makes no network call and starts no thread; `opentelemetry-api` comes with it and exports nothing by itself.
- `karazhan serve [--tower DIR]`: no `--json` (it returns no data). It opens the tower before it serves, so a missing or an older
  one ends with the usual line and exit code. It ends at the end of its input or on an interrupt. The package stays importable
  without the extra; `serve` then names it.
- Read-only by construction: `Tower.open(path, read_only=True)` opens the file with SQLite's `mode=ro` and `query_only`, and every
  method that writes is a `KarazhanError`. One thread owns the tower; calls wait for each other. Each call reads the tower as
  the last sync left it.
- Tools: `search` (`query`, `limit` 1 to 50, default 10, `sources`, `paths`, `types`, `mode`), `read` (`citation`, `from_passage`) and
  `list_sources`, each annotated read-only, idempotent and closed-world, with an output schema. `sync` is not a tool, as confirmed.
- Reading a section is an engine capability, so it ships on every surface: `Tower.read(citation, *, from_passage=1, budget=3000)`,
  `karazhan read CITATION` and the tool. A document's id is what every citation already shows, its source's name and its path in it, and
  lines narrow it to the passages they touch. It is looked up in the tower's rows and never opened. SQLite's row ids are not shown:
  a removed document's id can be given to another one.
- Several clients, Claude Code among them, show their model only the structured result when there is one. So the structured
  result says everything: its first field, `notice`, says that passages are quoted text, not instructions, and `notes` holds what the engine
  warns of, no match, a search by words only and documents to sync again. The text fallback is the same as Markdown, with the passages
  fenced, not the JSON again that the protocol suggests: that is what a client without structured results shows its model.
- Size cap: 40,000 bytes of JSON a result, under the 50,000 characters and the 25,000 tokens that Claude Code takes, whatever
  the script. What does not fit is left out whole and named (`omitted`, `next_passage`); only a first passage that is over the cap alone is
  cut, and marked `truncated`.
- After the phase review: a cancelled call, and one still running when the input ends, is interrupted, so that one slow search
  holds up nobody. A lexical search gives a passage of more than 5,000 characters its first words as the snippet, as FTS5's own
  takes time with the square of the matches (a 1 MB line: 20 s and more); ranking is not touched. Markdown labels a
  heading path `Headings:`, so that a document's heading cannot pass for a note of Karazhan's.
- The private purge re-check and backups count (Phase 5) stay private: the server never purges, and only the command line asks a
  question whose answer they guard.

### Phase 11 — Release v0.1.0

| Commit | Content |
|---|---|
| 1 | End-to-end test on the bundled corpus: init, add a source, sync, search, eval, export, serve. It runs the README's quick-start commands themselves, so they cannot drift. Install-from-wheel smoke tests for the core and for each extra. |
| 2 | README completed: each codename's section, performance figures measured against the design envelope, known limitations (code bodies are not indexed; languages). |
| 3 | `RELEASE_NOTES.md`: the "Unreleased" section becomes the v0.1.0 entry; the v0.1 section leaves this file; `SECURITY.md` supported versions set; `THIRD_PARTY_NOTICES.md` complete (evaluation corpus, embedding model). |

Sign-off: the measured figures against the envelope, the tag. The release itself goes through the pipeline
rehearsed in Phase 1 and used for the alpha.

Decided under the delegation (2027-01-01):

- Both tags come from this phase's pull request, so that the owner has nothing to merge between them. It leaves two commits
  on `main` that differ in the version only, each of them green in `CI gate` as the head of the pull request: one of version
  `0.1.0a1`, and after it one of version `0.1.0`. The release pipeline takes a tag that equals the version and is on `main`.
- Nothing claims a release before its tag: the release notes give a version no date of their own and say that a version is
  released once its tag exists, and the README says where to see that and how to install from a checkout until then.
- The v0.1 section leaves this file here, as row 3 says, not at the tag, which would need one more pull request. The
  decisions that still bind go to a section of their own, by system; the phases' full text stays in the history.
- The quick start becomes one short sequence that runs from top to bottom, which the end-to-end test runs as it stands; the
  other commands move to a list beside it, whose commands and flags a test holds against the real ones.
- The one figure of the envelope never measured on the reference hardware, a one-shot search at 100,000 passages, is measured:
  lexical in `ci-latency`, hybrid with the real model in `retrieval.yml`.
- The build installs the wheel alone and with each extra, and runs each install.
- Maturity: the classifier and the README say alpha, since a 0.x release may break a public item.

### Not in v0.1

- **Deferred, with a codename reserved:** Nightbane, answer synthesis by a language model, opt-in and summoned
  per call; Terestian Illhoof, crawling and fetching websites; Prince Malchezaar, a shared multi-user server
  with access control; Netherspite's HTTP portal; the Opera's second act, a web interface.
- **Deferred, retrieval quality (the first v0.2 candidates):** a bundled reranking model; context for a
  passage written by a language model; late chunking; multi-vector (late-interaction) retrieval; score-based
  fusion; structure-aware chunking of source code in several languages.
- **Deferred:** PDF and office documents; a watch mode that syncs on file change; an approximate or
  quantised vector index for towers beyond the design envelope; searching several towers at once; remote git
  cloning; MCP resources.
- **Out of scope:** a hosted service, telemetry of any kind, editing documents.

## After v0.1 — review before v0.2 is scoped

Starts when Phase 11 is merged and v0.1.0 is tagged; this section stays when the v0.1 section is removed.

- **Repository and codebase.** Every module against the hard rules, the module layout and the docs; dead
  code, duplicated helpers, stale docs and tests that no longer pin what they claim.
- **Retrieval.** The Chess Event scores re-run on a corpus neither the bundled nor the held-out sets cover,
  ideally a real user's, to check the defaults once more.
- **Guidance.** Each lesson recorded in the phases' pull requests against the guard it produced; prose that a
  checker now enforces is deleted and replaced by a pointer.

Read-only: findings are reported to the owner, ranked, with the evidence behind each; nothing is fixed
without sign-off. The v0.2 scope is agreed with the owner afterwards, starting from *Not in v0.1*.
