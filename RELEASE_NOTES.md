# Release notes

All notable changes to Karazhan are recorded here, in the form of
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow [Semantic Versioning](https://semver.org/);
while the version is 0.x, a minor release may break a public item, and the entry says so.

## [Unreleased]

### Added

- The `karazhan` package and command: `karazhan --version` and `python -m karazhan`. Python 3.11 to 3.14 on
  Linux, macOS and Windows; SQLite 3.37.2 or later.
- Karazhan needs click 8.2 or later (its one run-time dependency).
- The stability policy in `README.md`: what is public, and how it may change while the version is 0.x.
- The engineering base: a locked development environment set up by `tools/setup_dev_env.py`; lint, format,
  strict type and test gates with an offline guard and a 90 % branch-coverage floor, run together by
  `tools/verify.py`; pre-commit hooks with a secret scan; CI on every supported platform and Python version;
  a release pipeline that publishes to PyPI by trusted publishing with attestations.
- `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` and `SECURITY.md`.
- Guidance for coding agents: `AGENTS.md`, the contract every agent follows, imported by `CLAUDE.md`; for
  Claude Code, a development skill that routes each task to its detail, four agents (implementer, reader,
  reviewer, scribe), hooks that set up cloud sessions and check each edit, path rules, a workflow for
  changing what a tower stores, and the `/verify`, `/review-diff` and `/guidance-change` commands.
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
  already cloned git work tree; `auto` picks git at the top of a work tree. Nothing is read from a source yet.

### Changed

- The project is named Karazhan; it was planned as Project Karazhan.

[Unreleased]: https://github.com/Deluha/karazhan/commits/main
