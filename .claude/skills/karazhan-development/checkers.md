# Checkers

What each guard parses and what it rejects. The lessons loop of [recipes.md](recipes.md#the-lessons-loop)
picks the cheapest guard first: an existing lint rule, then a checker rule or a test, then a hook or a
permission, then one guidance line.

## Lint, types and tests

| Guard | Parses | Rejects |
|---|---|---|
| ruff `T20` | Python source | `print` (hard rule 2); `tools/` is exempt, as scripts write their report |
| ruff `TID251` | imports | `socket`, `http.client`, `urllib.request`, `requests`, `httpx` (hard rule 3); `src/karazhan/_download.py` and the tests that need them opt out per line |
| ruff `TID251` (`sqlite3`) | imports | `import sqlite3` or `_sqlite3` anywhere that does not opt out on the import line with `# noqa: TID251 - <why>`: `src/karazhan/_moroes.py`, `tools/sqlite_info.py` and the tests that need it (hard rule 5); no file is exempt as a whole, which would also lift the network ban |
| ruff `TID252` | imports | relative imports |
| ruff `S` | Python source | the bandit security checks |
| `mypy --strict` | `src`, `tests`, `tools`, for Linux, Windows and macOS | any type error, an unused or uncoded `type: ignore` |
| `tests/test_moroes.py` (`MIGRATION_HASHES`, fixture towers) | the SHA-256 of every file in `src/karazhan/_migrations/`, and `tests/fixtures/towers/` | a merged migration that was edited, a migration with no pinned hash, a pinned one that is gone (hard rule 5); a past schema version with no fixture tower |
| `tests/conftest.py` | every socket call during the test session | a lookup, connection or datagram off this machine |
| gitleaks | staged changes, then every commit and the tree in CI | a secret, by the rules of `.gitleaks.toml` |
| `scribe_write_guard.py` (scribe's PreToolUse hook, logic in `tools/agent_hooks.py`) | a Write or Edit call's `file_path` | a write inside the repository, or a payload it cannot read |
| actionlint, zizmor | `.github/workflows/` | workflow errors and insecure patterns |

## The repository's own checkers

Each is a script in `tools/` with its tests in `tests/` and a step in `tools/verify.py`; each prints one
line per problem, naming the rule, and exits 1 when there is any.

| Checker (verify step) | Parses | Rejects |
|---|---|---|
| `check_conventions.py` (`conventions`) | the paths git tracks or would track, or the paths given | a public module under `src/karazhan/` (hard rule 8); a test file outside `tests/`, markdown beyond the permanent docs and `.claude/` or `.github/` (hard rule 4), the evaluation corpus being left alone by every rule; a use of `sys.stdout`, `sys.stderr` or their `__…__` forms in `src/karazhan/` outside `_cli.py`, also through `import sys as x` or `from sys import stdout` (hard rule 2); a direct `os.write(1, …)` is not caught; in `tests/`, an f-string that puts `/` straight after an interpolated value (a path renders with a backslash on Windows; build the text from `Path`); in `src/karazhan/`, a comparison of a name called `kind`, `parser`, `embedder` or `reranker` with a literal a registry holds (`kind == "git"`; hard rule 1), the literals taken from `SOURCES`, `PARSERS`, `EMBEDDERS` and `RERANKERS` |
| `check_guidance_integrity.py` (`guidance`) | `AGENTS.md`, `CLAUDE.md`, every `.md` under `.claude/`, `evals/evals.json`, agent frontmatter | a link, anchor or `@` import that does not resolve; a contract file over 80 lines or 8 KiB; a skill reference with no routing row or several; an eval routed to no row; a path rule or command skill over 6 lines, naming no skill file or no ask-first gate; an agent model that is not a tier alias or differs from the roles table of `recipes.md` |
| `check_docs_sync.py` (`docs-sync`, and the `ci-docs-sync` job against the pull request's base) | the branch's commits since it left `origin/main` (or `main`, or `--base`) | a commit changing a documented area (`DOCUMENTED_AREAS`: `src/karazhan/` → `README.md`) when the doc did not move in the range; `[skip-docs]` on its own line in a commit body exempts that commit |
| `check_retrieval.py` (`retrieval`) | the bundled evaluation set `tests/evaluation/`, scored afresh, and the committed `baseline-<mode>.json` beside it | overall nDCG at 10 or recall at 10 significantly below the baseline (hard rule 6; the strata are shown, not gated); a baseline that is missing or was made from another set or in another mode |

`check_conventions.py` starts with the rules no lint rule covers and grows with the lessons loop.
`check_guidance_integrity.py` also checks that every hook command in `.claude/settings.json` and the
agents names a script that exists.

## Hooks and permissions

Hook logic lives in `tools/agent_hooks.py`, tested in `tests/test_agent_hooks.py`; the scripts in
`.claude/hooks/` only find it. `.claude/settings.json` wires them and holds the permissions.

| Guard | When | What it does |
|---|---|---|
| `session-start.sh` | A cloud session starts or resumes (`CLAUDE_CODE_REMOTE=true`) | Runs `tools/setup_dev_env.py` when a hash of `uv.lock`, `pyproject.toml`, `.pre-commit-config.yaml` and the set-up script differs from the stamp in `.venv`; reports a failure, never fails the session |
| `post_edit_check.py` | After an Edit or Write of a Python file in the repository | Runs `ruff check` and `check_conventions.py` on it and reports their findings to Claude (exit 2); never blocks on its own error |
| `scribe_write_guard.py` | Before the scribe writes | Refuses a write inside the repository |
| `permissions.allow` | Always | The verify, the checkers, `pytest`, `ruff` and read-only `git` commands run without a prompt |
| `permissions.ask` | Always | An edit of `AGENTS.md`, `CLAUDE.md`, `.claude/`, `.github/workflows/`, `.pre-commit-config.yaml` or `.gitleaks.toml` asks first |
| `permissions.deny` | Always | No read of `.env` files, keys or certificates; the named flags of the allowed commands that write files, run a program or send data (`git --output`, `git grep -O` or `--op…`; `ruff --fix`, `-o`, `--config`, `--cache-dir`; `pytest --basetemp`, `--junit…`, `--log-file`, `--debug`, `--pastebin`, file-writing `--cov-report` types, `--rootdir`, `cache_dir`, `log_file`) |

The hooks run `python3`: on a machine without it (some Windows set-ups), the post-edit hook reports
nothing and the scribe's guard does not block. With a `python3` older than 3.10 (macOS's own), the
post-edit hook checks nothing and the scribe's guard refuses every write. Allow rules match by
prefix, so the deny list is best-effort: it names known flags, and clustered short flags
(`ruff check -eo <file>`) still pass. Git accepts any unique prefix of a long option, so a
git rule denies the shortest unique prefix (`--ou`, `--op`). A
new allowed command gets its writing flags denied, with cases in `tests/test_claude_settings.py`.

## Adding a rule

1. Look for an existing ruff rule first; enable it in `pyproject.toml`.
2. Otherwise add the rule to the checker that owns the area, with a test that shows one violation and one
   compliant case.
3. Name the rule's hard rule or lesson in its message, so the person who hits it knows why.
