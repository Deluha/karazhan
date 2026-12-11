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

## Adding a rule

1. Look for an existing ruff rule first; enable it in `pyproject.toml`.
2. Otherwise add the rule to the checker that owns the area, with a test that shows one violation and one
   compliant case.
3. Name the rule's hard rule or lesson in its message, so the person who hits it knows why.
