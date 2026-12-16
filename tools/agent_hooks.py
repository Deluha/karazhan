"""The logic of the Claude Code hooks in ``.claude/hooks/``; each script there is a thin wrapper.

A hook reads one JSON payload from standard input. Exit code 2 sends its standard-error text back to
Claude: before a tool runs, that refuses the call; after it ran, it reports findings.
"""

import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TextIO

from tools import verify

ROOT = Path(__file__).resolve().parent.parent

REPORT = 2


def read_payload(stream: TextIO) -> dict[str, Any]:
    """The hook's JSON payload; anything but a JSON object is an error."""
    payload = json.load(stream)
    if not isinstance(payload, dict):
        raise ValueError("the hook payload is not a JSON object")
    return payload


def target_path(payload: dict[str, Any]) -> Path | None:
    """The file a Write or Edit call names, made absolute against the session's directory."""
    tool_input = payload.get("tool_input")
    file_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not isinstance(file_path, str) or not file_path:
        return None
    path = Path(file_path)
    if not path.is_absolute():
        path = Path(str(payload.get("cwd") or ".")) / path
    return path.resolve()


def is_inside(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def scribe_refusal(payload: dict[str, Any], root: Path = ROOT) -> str | None:
    """Why the scribe may not write this file, or None: its notes stay outside the repository."""
    path = target_path(payload)
    if path is None:
        return "scribe: the call names no file; refused"
    if is_inside(path, root):
        return (
            f"scribe: {path} is inside the repository; notes are kept outside it and never "
            "committed (write them to the directory the brief names)"
        )
    return None


def scribe_write_guard(
    stdin: TextIO = sys.stdin, stderr: TextIO = sys.stderr, root: Path = ROOT
) -> int:
    """PreToolUse hook of the scribe agent. It fails closed: a payload it cannot read is refused."""
    try:
        refusal = scribe_refusal(read_payload(stdin), root)
    except ValueError as error:  # json.JSONDecodeError is a ValueError
        refusal = f"scribe: unreadable hook payload ({error}); refused"
    if refusal is None:
        return 0
    stderr.write(refusal + "\n")
    return REPORT


Runner = Callable[[Sequence[str], Path], subprocess.CompletedProcess[str]]


def run_quietly(args: Sequence[str], root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(args), cwd=root, capture_output=True, encoding="utf-8", errors="replace", check=False
    )


def post_edit_findings(
    payload: dict[str, Any], root: Path = ROOT, run: Runner = run_quietly
) -> list[str]:
    """What ruff and the convention checker report on the Python file an edit just changed."""
    path = target_path(payload)
    if path is None or path.suffix != ".py" or not is_inside(path, root):
        return []
    if not (root / ".venv").is_dir():  # no development environment yet: nothing to run
        return []
    python = verify.dev_python(root)
    checks = (
        [python, "-m", "ruff", "check", "--output-format", "concise", str(path)],
        [python, str(root / "tools" / "check_conventions.py"), str(path)],
    )
    findings = []
    for args in checks:
        completed = run(args, root)
        if completed.returncode != 0:
            findings.append((completed.stdout + completed.stderr).strip())
    return findings


def post_edit_check(
    stdin: TextIO = sys.stdin,
    stderr: TextIO = sys.stderr,
    root: Path = ROOT,
    run: Runner = run_quietly,
) -> int:
    """PostToolUse hook: report lint and convention findings. It never blocks on its own error."""
    try:
        findings = post_edit_findings(read_payload(stdin), root, run)
    except Exception as error:  # the hook must never get in the way because it broke itself
        # Exit 0 keeps this line out of Claude's context; it shows in the hook's own log.
        stderr.write(f"post-edit check: the hook failed ({error!r}); nothing checked\n")
        return 0
    if not findings:
        return 0
    stderr.write("\n".join(findings) + "\n")
    return REPORT
