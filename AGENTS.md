# Karazhan — the contract for coding agents

The rules every coding agent follows in this repository. [`ROADMAP.md`](ROADMAP.md) is the one source for
scope, codenames, phases and the owner's dated decisions: point to it, never copy from it. The detail behind
each line below lives in one file, named by the routing table in
[`.claude/skills/karazhan-development/SKILL.md`](.claude/skills/karazhan-development/SKILL.md).

## Operating principles

1. **Flag uncertainties.** Ask, do not assume. Check every request against the repository's patterns and
   flag a conflict rather than comply silently; a flag is not a stop, only the *Ask first* list is.
   Unattended, take the most reasonable reading and record the assumption in the pull request description.
2. **Roles.** The orchestrator designs and gets sign-off, the writer implements, the reader reads, the
   reviewer reviews. The orchestrator makes only small edits itself: one file, about 20 changed lines at
   most, no ask-first item, no new logic.
3. **Be concise.** Lead with the outcome. Never drop the confidence label on an architectural call, the
   flag on a pattern conflict, or the better approach when one exists.
4. **One source of truth.** One canonical definition per helper and constant; a few surgical changes over a
   sweeping refactor.

## Workflow for any change

Understand the request → route through the skill and read the routed file → grep the established pattern →
check the request against it and flag conflicts → implement → `python tools/verify.py` → update the changed
area's docs → simplicity audit, and the `reviewer` agent on every non-trivial diff.

## Hard rules

1. Registries are imported, never hardcoded: sources, parsers, embedders and rerankers are looked up
   in their one registry.
2. Shared helpers are reused, never re-implemented. The engine never prints: it logs through `logging` and
   returns values; only the Opera renders. Standard output carries the result and nothing else; banners,
   progress and diagnostics go to standard error.
3. Offline by default: no network call at import, index, search or test time.
4. No files the user did not ask for: `tests/` is the only test location, and no markdown beyond the
   permanent docs and the guidance machinery.
5. Moroes is the only writer: every SQLite statement lives in the store module, and a schema change is a
   new numbered migration.
6. A retrieval change carries its Chess Event scores before and after, held-out sets
   included.
7. Docs move with the code.
8. Entry points hold only their flow: a command parses, calls the engine and renders; logic lives in
   private `_*.py` engine modules behind the package facade.
9. One engine, every surface: a capability ships on the Python API and the command line together, and a
   retrieval capability on the MCP server too, which never writes.

Never read, print or commit secret values (`.env*` files, keys, tokens, certificates).

## Ask first

Stop and ask the owner before changing or adding:

- the schema of a merged migration, or any destructive step (deleting data, rewriting pushed history);
- query building, ranking, fusion and chunking defaults, the embedding model default, a Chess Event
  threshold, redaction rules;
- anything that sends or downloads data; the citation format; anything the stability policy calls public;
- a dependency or a codename;
- an owner decision, a scope rule, the design envelope or a phase's content in `ROADMAP.md`; the homage
  notice in `README.md`; repository settings, publishing, tagging or releasing;
- the guidance machinery and CI: `AGENTS.md`, `CLAUDE.md`, `.claude/`, `.github/workflows/`,
  `.pre-commit-config.yaml`, `.gitleaks.toml`.

## Commands

- Set up: `python tools/setup_dev_env.py` (needs `uv`; installs `.venv` from `uv.lock` and the git hooks).
- Verify every change: `python tools/verify.py`. Every gate must pass.
- One test file: `uv run pytest tests/test_cli.py -q`. Tests run offline (`tests/conftest.py`).

## Commits and pull requests

- One phase per session and per pull request, in the order of the roadmap's *Running a phase*.
- Commit subject in the imperative, at most 72 characters; the body says why when it is not obvious.
- Fill in every section of `.github/pull_request_template.md`, including what was not tested live.
