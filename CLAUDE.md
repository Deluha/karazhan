# Karazhan — guidance for Claude Code sessions

Interim file. Phase 2 of [`ROADMAP.md`](ROADMAP.md) replaces it with the contract (`AGENTS.md`, with
`CLAUDE.md` importing it), whose wording the owner confirms at that phase's sign-off. Until then this file
only points; where it and the roadmap differ, the roadmap wins.

## State of the repository

Phase 1 built the engineering base: the `karazhan` package in `src/karazhan/` (its only command is
`karazhan --version`), tests in `tests/`, the gates, pre-commit hooks and CI. There is no `.claude/`
directory or product feature yet; Phase 2 adds the agent guidance. The roadmap's *Status* table says which
phase is next. `CONTRIBUTING.md` describes the set-up and the gates.

## Working here

- Work follows the roadmap's *Running a phase* section: one phase per session and per pull request, in
  order, each starting only when the previous phase's pull request is merged and its own sign-off items are
  confirmed by the owner.
- At the start of a phase read the whole roadmap once (*Running a phase*, step 1). It is about 41 KiB, so
  afterwards re-read the section in hand rather than reloading the file.
- The roadmap is the single source for scope, codenames, hard rules and owner decisions. Point to it rather
  than copying from it, here or in any other doc.
- Attended, ask rather than assume. Unattended, take the most reasonable reading and record the assumption
  in the pull request description.
- Cloud development sessions run in the `karazhan-dev` environment (limited network with package
  registries allowed, no setup script or variables yet).
- Run `/clear` between unrelated tasks.

## Commands

- Set up: `python tools/setup_dev_env.py` (needs `uv`; installs `.venv` from `uv.lock` and the git hooks).
- Verify every change: `python tools/verify.py` (ruff lint and format, strict mypy for Linux, Windows and
  macOS, and the tests with the 90 % coverage floor), one pass/fail table. All gates must pass.
- A single test: `uv run pytest tests/test_cli.py -q`.
- Tests run offline: `tests/conftest.py` blocks every lookup and connection off this machine.

The Phase 2 contract replaces this list.

## Ask first

The proposed list is the *Ask first* item under Phase 2 in the roadmap, final at that phase's sign-off.
Until then, ask before:

- Changing a dated owner decision, a scope rule, the design envelope or a phase's content in `ROADMAP.md`.
- Changing the homage notice in `README.md` (see *Name and homage* in the roadmap).
- Adding a dependency or a codename, or anything that sends or downloads data.
- Changing repository settings, publishing, tagging or releasing.
- Adding or changing guidance machinery and CI outside the phase that introduces them: this file and the
  paths named in the roadmap's list.

Never read, print or commit secret values (`.env*` files, keys, tokens).

## Compact instructions

Keep: the owner's decisions and sign-offs, the task and its acceptance criteria, the phase and commit in
hand, files changed and what is left, and the output of any failing check.
Drop: file dumps, finished exploration, and roadmap text that can be read again.
