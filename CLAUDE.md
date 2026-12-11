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
- **Cloud environment.** Sessions run in `karazhan-dev`: limited network with the package registries
  (PyPI included) and `test-files.pythonhosted.org` allowed, no setup script and no variables. To try a
  release candidate published to TestPyPI, in a scratch virtual environment (never the project's
  `.venv`), take only Karazhan's wheel from TestPyPI and every dependency from PyPI, since anyone can
  upload to TestPyPI:
  `uvx pip download --no-deps --index-url https://test.pypi.org/simple/ --dest <dir> "karazhan==<version>"`
  `uv pip install --find-links <dir> "karazhan==<version>"`
- Run `/clear` between unrelated tasks.

## Compact instructions

Keep: the owner's decisions and sign-offs, the task and its acceptance criteria, the phase and commit in
hand, files changed and what is left, and the output of any failing check.
Drop: file dumps, finished exploration, and roadmap text that can be read again.
