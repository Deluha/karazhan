# Checkers

What each guard parses and what it rejects. The lessons loop of [recipes.md](recipes.md#the-lessons-loop)
picks the cheapest guard first: an existing lint rule, then a checker rule or a test, then a hook or a
permission, then one guidance line.

## Lint, types and tests

| Guard | Parses | Rejects |
|---|---|---|
| ruff `T20` | Python source | `print` (hard rule 2); `tools/` is exempt, as scripts write their report |
| ruff `TID251` | imports | `socket`, `http.client`, `urllib.request`, `requests`, `httpx` (hard rule 3) |
| ruff `TID252` | imports | relative imports |
| ruff `S` | Python source | the bandit security checks |
| `mypy --strict` | `src`, `tests`, `tools`, `.claude/hooks`, for Linux, Windows and macOS | any type error, an unused or uncoded `type: ignore` |
| `tests/conftest.py` | every socket call during the test session | a lookup, connection or datagram off this machine |
| gitleaks | staged changes, then every commit and the tree in CI | a secret, by the rules of `.gitleaks.toml` |
| `scribe_write_guard.py` (scribe's PreToolUse hook, logic in `tools/agent_hooks.py`) | a Write or Edit call's `file_path` | a write inside the repository, or a payload it cannot read |
| actionlint, zizmor | `.github/workflows/` | workflow errors and insecure patterns |

## The repository's own checkers

Each is a script in `tools/` with its tests in `tests/` and a step in `tools/verify.py`; each prints one
line per problem, naming the rule, and exits 1 when there is any.

| Checker (verify step) | Parses | Rejects |
|---|---|---|
| `check_conventions.py` (`conventions`) | the paths git tracks or would track, or the paths given | a public module under `src/karazhan/` (hard rule 8); a test file outside `tests/`, markdown beyond the permanent docs and `.claude/` or `.github/` (hard rule 4) |
| `check_guidance_integrity.py` (`guidance`) | `AGENTS.md`, `CLAUDE.md`, every `.md` under `.claude/`, `evals/evals.json`, agent frontmatter | a link, anchor or `@` import that does not resolve; a contract file over 80 lines or 8 KiB; a skill reference with no routing row or several; an eval routed to no row; a path rule or command skill over 6 lines, naming no skill file or no ask-first gate; an agent model that is not a tier alias or differs from the roles table of `recipes.md` |
| `check_docs_sync.py` (`docs-sync`, and the `ci-docs-sync` job against the pull request's base) | the branch's commits since it left `origin/main` (or `main`, or `--base`) | a commit changing a documented area (`DOCUMENTED_AREAS`: `src/karazhan/` → `README.md`) when the doc did not move in the range; `[skip-docs]` on its own line in a commit body exempts that commit |

`check_conventions.py` starts with the rules no lint rule covers and grows with the lessons loop.

## Adding a rule

1. Look for an existing ruff rule first; enable it in `pyproject.toml`.
2. Otherwise add the rule to the checker that owns the area, with a test that shows one violation and one
   compliant case.
3. Name the rule's hard rule or lesson in its message, so the person who hits it knows why.
