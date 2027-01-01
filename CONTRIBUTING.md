# Contributing to Karazhan

Thank you for helping. The planned scope and its rules are in [`ROADMAP.md`](ROADMAP.md); a change outside
that scope starts as an issue, not a pull request.

## Set-up

You need [uv](https://docs.astral.sh/uv/) and git. From the repository root:

```bash
python tools/setup_dev_env.py
```

This is the one documented path: it installs the locked development environment into `.venv` (from
`uv.lock`) and the git hooks of `.pre-commit-config.yaml`. A dev container in `.devcontainer/` runs the same
script. The environment holds the `embeddings` extra, so it needs a platform that onnxruntime has wheels for:
there is none for Intel macOS or musl Linux.

## QA gates

```bash
python tools/verify.py
```

It runs every gate with the development environment and prints one pass/fail table:

| Gate | Tool |
|---|---|
| lint | `ruff check` |
| format | `ruff format --check` |
| conventions | `tools/check_conventions.py`: the hard rules of `AGENTS.md` that no lint rule covers |
| guidance | `tools/check_guidance_integrity.py`: the agent guidance's links, budget and routing |
| docs-sync | `tools/check_docs_sync.py`: a change under `src/karazhan/` moves `README.md` |
| types | `mypy` in strict mode, for Linux, Windows and macOS |
| retrieval | `tools/check_retrieval.py`: each mode of search on the bundled evaluation set is not significantly worse than its baseline |
| tests | `pytest` with branch coverage of at least 90 % |

The `retrieval` gate fails when, for a mode of search, the overall nDCG at 10 or recall at 10 on
`tests/evaluation/` is significantly worse than its committed `baseline-lexical.json`, `baseline-vector.json`
or `baseline-hybrid.json` (a bootstrap interval, not a raw difference), or when that baseline was made from
another set or mode. It scores vector and hybrid search with the hashing embedder, which needs no download:
that guards the plumbing, the chunker, what is embedded and the fusion, not the real model.

Update the baseline only after a change to the set, a significant gain, or a drop the maintainer has signed
off: run `python tools/check_retrieval.py --update` and commit the new file. After a drop that is not
significant, leave it, so that losses add up against it. On the same set `--update` refuses to write a lower
nDCG or recall at 10; `--accept-drop MODE` overrides that for one mode, whose drop is signed off, and is
given once for each such mode. A baseline that is kept does not stop the others from being written, and the
command then exits 1.

Tests run offline: from start-up, `tests/conftest.py` makes any host name lookup, and any connection or
datagram to an address other than this machine, fail (its docstring names the known gaps). The hooks scan
staged changes for secrets and run ruff at commit, and run the fast tests at push. CI runs the gates on
Linux, macOS and Windows with every supported Python version, on the lowest declared dependency versions
and on the oldest supported SQLite, then scans the history for secrets and audits the workflows; on a
pull request it also checks that the docs moved with the code (`[skip-docs]` on its own line in a commit
body exempts that commit). A pull request merges only when the `CI gate` check passes.

The latency check of the design envelope (search over a generated tower of 100,000 passages, 95th percentile
in a warm process: lexical under 100 ms, failing at 200 ms; vector and hybrid, on random vectors and without a
model, failing at 250 ms and 500 ms; and the median of one-shot searches, a new process each, under 2 s) is
not one of the gates of `tools/verify.py`: it builds the tower, which takes about a minute, so
`tests/test_latency.py` is skipped unless asked for, and CI runs it as `ci-latency`. The one-shot hybrid search
loads the real embedding model, so it is skipped until `karazhan model pull` has fetched it; `retrieval.yml`
runs it. Run the check with the figures shown:

```bash
KARAZHAN_LATENCY=1 uv run pytest tests/test_latency.py -s --no-cov
```

## Working with a coding agent

[`AGENTS.md`](AGENTS.md) is the contract every coding agent follows here: the hard rules, the workflow
for a change and what to ask the maintainer first. Claude Code reads it through `CLAUDE.md`, and
`.claude/` holds the rest: the `karazhan-development` skill, the agents, the hooks and the settings. A
change to any of them follows the skill's `workflows/changing-guidance.md`.

## Branches and pull requests

- Branch from `main`; one topic per branch and per pull request.
- Fill in the pull request template, including what you could not test.
- Keep the docs in step: a change to what a user sees updates `README.md` and adds an entry under
  "Unreleased" in `RELEASE_NOTES.md`.
- A new dependency, a change to anything the stability policy in `README.md` calls public, and a change to
  CI or the hooks are discussed with the maintainer first.

## Commit messages

An imperative subject of at most 72 characters ("Add the store API", not "Added" or "Adds"). The body says
why when it is not obvious from the change.

## Releasing

For the maintainer:

1. Set the version with `uv version X`, which writes `pyproject.toml` and `uv.lock`.
2. In `RELEASE_NOTES.md`, turn what stands under "Unreleased" into the entry of that version, leave an empty
   "Unreleased" above it and move the links at the foot. A pre-release (`0.2.0a1`) has no entry of its own: before
   it, write the entry of its final version (`0.2.0`). `tests/test_release.py` holds the package version to that
   entry.
3. Merge, then tag that commit of `main` as `vX` and push the tag. `release.yml` refuses a tag that is not the
   package version or not on `main`.
4. Approve the publish in the environment `pypi`.

A run of `release.yml` by hand publishes to TestPyPI instead, as a rehearsal. What a release does to the
phases of the roadmap is in [`ROADMAP.md`](ROADMAP.md), *Running a phase*.

## Licence of contributions

Karazhan is MIT-licensed. By contributing you agree that your contribution is licensed under the same
[`LICENSE`](LICENSE).
