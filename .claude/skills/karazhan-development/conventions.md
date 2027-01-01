# Conventions

The full form of each hard rule of `AGENTS.md`, the simplicity audit and error handling. A rule that a
checker enforces says which one; [checkers.md](checkers.md) says what it parses.

## The hard rules in full

1. **Registries are imported, never hardcoded.** Sources (Phase 4), parsers (Phase 4), embedders
   (Phase 8) and rerankers (Phase 9) are each looked up in their one registry by name. No `if kind == "markdown"` chain outside the
   registry; adding one means one registration, not edits in several places. Guarded by
   `tools/check_conventions.py` (`registry`).
2. **Shared helpers are reused.** Before writing a helper, grep for one (see
   [recipes.md](recipes.md#grep-before-coding)); extend the canonical one rather than copy it. The engine
   never prints and never writes to `sys.stdout`: it logs through `logging.getLogger(__name__)` and returns
   values. Only the Opera (`_cli.py`) renders. Standard output carries the result and nothing else, so it
   can be piped; banners, progress and diagnostics go to standard error. Ruff `T20` guards `print`;
   `tools/check_conventions.py` guards `sys.stdout` and `sys.stderr` outside `_cli.py`.
3. **Offline by default.** No network call at import, index, search or test time. A download runs only on
   an explicit command, pinned to a revision and verified by checksum, and it is an ask-first item. Guarded
   by the ruff ban on network modules (`TID251`) and the offline fixture in `tests/conftest.py`.
4. **No files the user did not ask for.** Tests live in `tests/` only. Markdown is limited to the permanent
   docs at the root (`README.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`,
   `RELEASE_NOTES.md`, `ROADMAP.md`, `THIRD_PARTY_NOTICES.md`, `AGENTS.md`, `CLAUDE.md`) and the guidance
   machinery under `.claude/` and `.github/`; the evaluation corpus holds other projects' files as they are. Notes, plans and scratch files stay outside the repository (the `scribe` agent). Guarded
   by `tools/check_conventions.py`.
5. **Moroes is the only writer.** Every SQLite statement lives in the store module; a schema change is a
   new numbered, forward-only migration, never an edit of a merged one. Guarded by the ruff ban on `sqlite3`
   (`TID251`); `_moroes.py`, `tools/sqlite_info.py` and a test that needs it opt out per line, with a reason.
6. **A retrieval change carries its Chess Event scores**, before and after, on the bundled and the held-out
   sets, in the pull request; [workflows/retrieval-changes.md](workflows/retrieval-changes.md) says how.
   Guarded by `tools/check_retrieval.py`, which fails on a significant drop on the bundled set.
7. **Docs move with the code.** A change to what a user sees updates `README.md` and adds an entry under
   "Unreleased" in `RELEASE_NOTES.md`. `tools/check_docs_sync.py` guards the documented areas of its
   `DOCUMENTED_AREAS`; the release-notes entry is checked in review.
8. **Entry points hold only their flow.** A command parses its arguments, calls the engine and renders the
   result. Logic lives in private `_*.py` modules behind the facade `karazhan/__init__.py`, which re-exports
   the public names in `__all__`. Guarded by `tools/check_conventions.py` (no public module).
9. **One engine, every surface.** A capability ships on the Python API and the command line in the same
   pull request, and a retrieval capability on the MCP server too, which is read-only: nothing that writes
   becomes a tool. Never two implementations of one capability.

Never read, print or commit secret values: `.env*` files, keys, tokens, certificates. Guarded by the
deny rules of `.claude/settings.json` and the secret scan.

## Simplicity audit

Run it on your own diff before asking for review. For each item, fix it or say why not:

- Is there code nobody calls yet? Remove it; a later phase adds it with its caller.
- Is a value or helper defined twice? Keep one canonical definition.
- Is there an abstraction with one implementation and no planned second one in the roadmap? Inline it.
- Could the change touch fewer files or fewer lines and still meet the request?
- Does every new public name, flag or output field appear in the stability policy's sense on purpose?
- Does each test pin behaviour a user or a later phase relies on, not an implementation detail?

## Error handling

- Fail loudly at the boundary, never silently inside. An expected failure (a missing tower, an unreadable
  file) is a typed exception from the engine, caught by the Opera, rendered as one clear line on standard
  error with the exit code of [style.md](style.md#exit-codes).
- Never catch `Exception` to hide a bug. A broad `except` is allowed only where the contract says the
  component must not fail (a hook, a per-file step of a sync that reports and skips) and it logs what it
  caught.
- A per-item failure in a batch (one file of a sync) is reported and skipped, never fatal to the batch.
- Messages name the thing and the remedy: "tower not found in /path or its parents; run `karazhan init`".
