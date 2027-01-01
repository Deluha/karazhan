# QA and CI

## The verify command

`python tools/verify.py` runs every gate with the development environment (`.venv`) and prints one
pass/fail table; a failing step's output goes to standard error. Every commit passes it. Its steps are the
`STEPS` tuple of `tools/verify.py`; a phase that adds a gate adds its step there and to the test that lists
the steps.

| Step | What it runs |
|---|---|
| `lint`, `format` | `ruff check` and `ruff format --check` on the whole tree |
| `conventions`, `guidance`, `docs-sync` | The repository's checkers, described in [checkers.md](checkers.md) |
| `types`, `types-windows`, `types-macos` | `mypy --strict` for each platform's stubs |
| `retrieval` | `tools/check_retrieval.py`: each mode of search scored on the bundled set against its committed baseline, the vector and hybrid modes with the hashing embedder |
| `tests` | `pytest` with branch coverage of `src/karazhan`, floor 90 % |

`/verify` runs it. A single test file: `uv run pytest tests/test_cli.py -q`.

## Hooks

`.pre-commit-config.yaml`, installed by `tools/setup_dev_env.py`: a secret scan, file hygiene and ruff at
commit; the fast tests (`pytest -x --no-cov`) at push. Never bypass them with `--no-verify`.

## CI workflows

| Workflow | Jobs |
|---|---|
| `.github/workflows/ci.yml` | `ci-tests` (Linux, macOS, Windows × every supported Python), `ci-tests-lowest`, `ci-tests-oldest-sqlite`, `ci-pre-commit` (every hook, then the pinned history and tree secret scan), `ci-workflows` (actionlint and zizmor), `ci-build`, `ci-build-rehearsal` (the TestPyPI rehearsal's build, nothing published), `ci-docs-sync` (`tools/check_docs_sync.py` against the pull request's base), `ci-latency` (the search latency check on a generated 100,000-passage tower, `KARAZHAN_LATENCY=1`: lexical p95 against the envelope with a 2x margin, vector p95 under 250 ms and hybrid p95 under 500 ms on random vectors, and the median of one-shot lexical searches, a new process each, under 2 s; it runs on the envelope's reference hardware, `ubuntu-24.04` with Python 3.11), all ending in `CI gate`, the one required check |
| `.github/workflows/retrieval.yml` | `scores` (hybrid search with the real embedding model against lexical and vector search, on the bundled and the held-out sets) and `speed` (indexing throughput, one-shot search of the evaluation documents, and the median of one-shot lexical and hybrid searches of 100,000 passages under 2 s, the hybrid one with the real model); weekly, by hand, and on a pull request labelled `real-model`; it downloads, reports on the run's summary and is not part of `CI gate` |
| `.github/workflows/build.yml` | sdist and wheel, metadata check, the wheel installed alone and with each extra and each install run by `tools/smoke_wheel.py`, the tests run from the unpacked sdist |
| `.github/workflows/release.yml` | Publish by trusted publishing with attestations, in a protected environment |

Rules for any workflow change (an ask-first item): third-party actions pinned to a full commit SHA with the
version in a comment; `permissions: {}` at the top and the least each job needs; `persist-credentials:
false`; no `pull_request_target`; a downloaded tool pinned and checksum-verified; a new job added to the
`needs` of `CI gate`. actionlint and zizmor must pass.

## Dependency policy

- A new dependency, run-time or development, is an ask-first item: name it, its licence, its last release
  and why the standard library or a present dependency does not do.
- Run-time dependencies take a lower bound only (`click>=8.2`) in `pyproject.toml`; `ci-tests-lowest`
  proves the bound. The `mcp` extra alone has an upper bound too (`ROADMAP.md`, *Netherspite*). Development tools live in dependency groups, never in a published extra.
- When a change calls a dependency API the code did not use before, run the suite at the lowest supported
  versions (`uv sync --resolution lowest-direct`, then `uv run --no-sync pytest -q`) before review, and use
  no API that the lowest version deprecates or lacks.
- `uv.lock` pins the development environment; change it with `uv lock`, never by hand, and commit it with
  the `pyproject.toml` change.
- Embeddings and the MCP server are optional extras; the core stays small.
- Dependabot proposes updates weekly with a cooldown; review its changelog before merging.
