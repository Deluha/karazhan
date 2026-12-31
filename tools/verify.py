"""Run every QA gate and print one pass/fail table: ``python tools/verify.py``.

The gates run with the development environment's interpreter (``.venv``) when it exists, so the
command works whether or not that environment is activated. Later phases add their steps to STEPS.
"""

import os
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Step:
    """One gate: a name and the arguments given to the development interpreter.

    ``notices`` says that its standard error is shown when it passes too.
    """

    name: str
    args: tuple[str, ...]
    notices: bool = False


@dataclass(frozen=True)
class Outcome:
    step: Step
    passed: bool
    seconds: float
    output: str
    notice: str = ""  # what a step that passed has to say all the same


STEPS: tuple[Step, ...] = (
    Step("lint", ("-m", "ruff", "check", ".")),
    Step("format", ("-m", "ruff", "format", "--check", ".")),
    Step("conventions", ("tools/check_conventions.py",)),
    Step("guidance", ("tools/check_guidance_integrity.py",)),
    Step("docs-sync", ("tools/check_docs_sync.py",)),
    Step("types", ("-m", "mypy")),
    # Each platform's stubs differ (Windows sockets have no sendmsg): check them all from any host.
    Step("types-windows", ("-m", "mypy", "--platform", "win32")),
    Step("types-macos", ("-m", "mypy", "--platform", "darwin")),
    Step("retrieval", ("tools/check_retrieval.py",), notices=True),
    Step("tests", ("-m", "pytest", "-q", "--cov", "--cov-report=term-missing:skip-covered")),
)


def dev_python(root: Path = ROOT) -> str:
    """The interpreter of the development environment, or the current one when there is none."""
    scripts = "Scripts" if sys.platform == "win32" else "bin"
    name = "python.exe" if sys.platform == "win32" else "python"
    candidate = root / ".venv" / scripts / name
    return str(candidate) if candidate.exists() else sys.executable


def run_step(step: Step, python: str) -> Outcome:
    start = time.perf_counter()
    completed = subprocess.run(
        [python, *step.args],
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONUTF8": "1"},
        check=False,
    )
    return Outcome(
        step=step,
        passed=completed.returncode == 0,
        seconds=time.perf_counter() - start,
        output=completed.stdout + completed.stderr,
        notice=completed.stderr if step.notices else "",
    )


def render_table(outcomes: Sequence[Outcome]) -> str:
    width = max((len(o.step.name) for o in outcomes), default=4)
    lines = [f"{'step':<{width}}  result  seconds", f"{'-' * width}  ------  -------"]
    for o in outcomes:
        result = "pass" if o.passed else "FAIL"
        lines.append(f"{o.step.name:<{width}}  {result:<6}  {o.seconds:7.1f}")
    verdict = "all gates pass" if all(o.passed for o in outcomes) else "some gates FAIL"
    lines.append(verdict)
    return "\n".join(lines) + "\n"


def main(steps: Sequence[Step] = STEPS) -> int:
    python = dev_python()
    outcomes: list[Outcome] = []
    for step in steps:
        sys.stderr.write(f"running {step.name}...\n")
        outcome = run_step(step, python)
        if not outcome.passed:
            sys.stderr.write(f"--- {step.name} failed ---\n{outcome.output}\n")
        else:
            sys.stderr.write(outcome.notice)
        outcomes.append(outcome)
    sys.stdout.write(render_table(outcomes))
    return 0 if all(o.passed for o in outcomes) else 1


if __name__ == "__main__":
    sys.exit(main())
