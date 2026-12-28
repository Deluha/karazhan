@AGENTS.md

## Claude Code only

- **Skill.** `karazhan-development` routes every task to the one file that holds its detail; read the
  routed file before you change anything. Route each commit through its workflow file.
- **Agents** in `.claude/agents/`: `implementer` (writes from a complete brief), `reader` (read-only, for a
  read over more than three files), `reviewer` (reviews the diff independently; never the author, never
  edits), `scribe` (notes outside the repository, never committed). Their tiers are in the roles table of
  the skill's `recipes.md`.
- **Commands:** `/verify`, `/review-diff`, `/guidance-change`.
- **Hooks.** At session start in a cloud session, `.claude/hooks/session-start.sh` runs
  `tools/setup_dev_env.py` when anything that decides the install changed. After a Python edit,
  `.claude/hooks/post_edit_check.py` runs ruff and the convention checker and reports what it finds.
- **Cloud environment.** Sessions run in `open-source-dev`, shared with the other open source projects: limited
  network with the package registries (PyPI included) and `test-files.pythonhosted.org` allowed, no
  variables, and a setup script that does nothing for this repository. To try a
  release candidate published to TestPyPI, take only Karazhan's wheel from TestPyPI and every
  dependency from PyPI (anyone can upload to TestPyPI), with `<scratch>` outside the repository:
  `uv venv <scratch>/venv`
  `uvx pip download --no-deps --only-binary :all: --index-url https://test.pypi.org/simple/ --dest <scratch>/wheels "karazhan==<version>"`
  `uv pip install --python <scratch>/venv --find-links <scratch>/wheels "karazhan==<version>"`
- Run `/clear` between unrelated tasks.

## Compact instructions

Keep: the owner's decisions and sign-offs, the task and its acceptance criteria, the phase and commit in
hand, files changed and what is left, and the output of any failing check.
Drop: file dumps, finished exploration, and roadmap text that can be read again.
