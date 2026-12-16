""".claude/settings.json: which commands run without a prompt.

Allow rules match by prefix, so the known flags of each allowed command that write files, run a
program or send data are denied (best-effort: see the skill's ``checkers.md``). These cases pin both
sides. The matcher follows Claude Code's documented rule syntax: ``*``
matches any text, and a trailing `` *`` also matches the bare command. It is a model of that
syntax, not Claude Code itself.
"""

import json
import re

import pytest

from tools import agent_hooks

SETTINGS = agent_hooks.ROOT / ".claude" / "settings.json"

pytestmark = pytest.mark.skipif(not SETTINGS.is_file(), reason="the sdist carries no .claude/")


def bash_patterns(kind: str) -> list[re.Pattern[str]]:
    rules = json.loads(SETTINGS.read_text(encoding="utf-8"))["permissions"][kind]
    patterns = []
    for rule in rules:
        if rule.startswith("Bash(") and rule.endswith(")"):
            text = rule[5:-1]
            bare = text.endswith(" *")
            body = ".*".join(re.escape(part) for part in (text[:-2] if bare else text).split("*"))
            patterns.append(re.compile(body + ("( .*)?" if bare else "")))
    return patterns


def runs_without_prompt(command: str) -> bool:
    def matches(kind: str) -> bool:
        return any(p.fullmatch(command) for p in bash_patterns(kind))

    return matches("allow") and not matches("deny")


@pytest.mark.parametrize(
    "command",
    [
        "python tools/verify.py",
        "python tools/check_guidance_integrity.py",
        "uv run pytest tests/test_cli.py -q",
        "uv run --locked pytest -q -x --no-cov",
        "uv run pytest --cov-report=term-missing",
        "uv run pytest --cov-report=term-missing:skip-covered",
        "uv run pytest --cov-report=term tests/test_cli.py::test_version",
        "uv run ruff check .",
        "uv run ruff check --output-format=concise src",
        "uv run ruff format --check .",
        "git status",
        "git diff origin/main...HEAD",
        "git log --oneline -5",
        "git show HEAD --stat",
    ],
)
def test_everyday_commands_run_without_a_prompt(command: str) -> None:
    assert runs_without_prompt(command)


@pytest.mark.parametrize(
    "command",
    [
        "git diff --output=notes.txt",
        "git log --outp=notes.txt",
        "uv run ruff check --fix .",
        "uv run ruff check --add-noqa .",
        "uv run ruff check -o report.txt .",
        "uv run ruff check . -o report.txt",
        "uv run ruff check --output-file=report.txt .",
        "uv run ruff check --config 'fix = true' .",
        "uv run ruff check --cache-dir /tmp/x .",
        "uv run ruff format .",
        "uv run ruff format --check --cache-dir /tmp/x .",
        "uv run pytest --basetemp=.claude",
        "uv run pytest --junitxml=report.xml",
        "uv run pytest --log-file=notes.log",
        "uv run pytest --debug=trace.log",
        "uv run pytest --pastebin=all",
        "uv run pytest --cov-report=xml:coverage.xml",
        "uv run pytest --cov --cov-report=markdown",
        "uv run pytest --cov --cov-report=json",
        "uv run pytest --cov --cov-report lcov",
        "uv run pytest --cov --cov-report=annotate",
        "git grep -Otouch hello",
        "git grep --open-files-in-pager=rm -l -e .",
        "git grep --op=touch hello",
        "uv run pytest --cov-report xml:/tmp/coverage.xml",
        "uv run --locked pytest --cov-report html:/tmp/cov",
        "uv run pytest --rootdir=/tmp/elsewhere",
        "uv run --locked pytest -o cache_dir=/tmp/x",
        "uv run --locked pytest -o log_file=notes.log",
        "git push",
        "git commit -m x",
    ],
)
def test_commands_that_write_or_send_need_a_prompt(command: str) -> None:
    assert not runs_without_prompt(command)
