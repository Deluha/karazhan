"""Chess Event's regression gate: ``python tools/check_retrieval.py [--update]``.

Scores the bundled set (``tests/evaluation``) and compares each mode of search with its committed
baseline. A mode fails when its overall nDCG at 10 or recall at 10 is significantly worse
(``ROADMAP.md``, *Measured retrieval*), or when its baseline is missing or was made from another
set. A stratum's scores are shown, not gated. ``--update`` writes the current scores as the
baselines.
Prints a table and one line per problem for each mode, and exits 1 when there is a problem.
"""

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from karazhan import EvalComparison, EvalReport, KarazhanError, compare, evaluate_set
from karazhan._chess import load_report

ROOT = Path(__file__).resolve().parent.parent
EVALUATION = Path("tests", "evaluation")
# Each mode of search and how the bundled set is scored with it. A later phase adds its own.
MODES: dict[str, Callable[[Path], EvalReport]] = {"lexical": evaluate_set}
GATED = ("ndcg_at_10", "recall_at_10")
UPDATE = "python tools/check_retrieval.py --update"


def baseline_path(root: Path, mode: str) -> Path:
    return root / EVALUATION / f"baseline-{mode}.json"


def render_table(mode: str, report: EvalReport, comparison: EvalComparison | None) -> str:
    """nDCG at 10 of each stratum and the gated metrics overall, beside the baseline's if any."""
    rows = [
        (name, "ndcg_at_10", scores.ndcg_at_10, comparison and comparison.strata.get(name))
        for name, scores in report.strata.items()
    ]
    rows += [
        ("overall", metric, getattr(report.overall, metric), comparison and comparison.overall)
        for metric in GATED
    ]
    width = max(len(group) for group, *_ in rows)
    lines = [
        f"retrieval, {mode}: {report.set_name} {report.set_version}",
        f"{'group':<{width}}  {'metric':<12}  before   after  difference",
    ]
    for group, metric, after, differences in rows:
        if after is None:  # no question of the group has an answer
            continue
        before, change = "-", "-"
        if differences:
            found = differences[metric]
            before, change = f"{found.before:.4f}", f"{found.difference:+.4f}"
        lines.append(f"{group:<{width}}  {metric:<12}  {before:>6}  {after:.4f}  {change:>10}")
    return "\n".join(lines) + "\n"


def verdict(mode: str, comparison: EvalComparison) -> tuple[bool, str]:
    """Whether the mode passes, and what to say about its gated metrics."""
    problems = [
        f"retrieval: {mode} {metric} is significantly worse than its baseline:"
        f" {found.before:.4f} to {found.after:.4f} (difference {found.difference:+.4f},"
        f" 95 % interval {found.low:+.4f} to {found.high:+.4f}); a significant drop needs the"
        f' owner\'s sign-off (ROADMAP.md, "Measured retrieval"), and with it run "{UPDATE}"\n'
        for metric, found in comparison.overall.items()
        if metric in GATED and found.worse
    ]
    if problems:
        return False, "".join(problems)
    better = [metric for metric in GATED if comparison.overall[metric].better]
    if better:
        return True, (
            f"retrieval: {mode} {' and '.join(better)} significantly better than the baseline;"
            f' keep the gain with "{UPDATE}"\n'
        )
    return True, ""


def write_baseline(path: Path, report: EvalReport) -> None:
    # As bytes, so that the line endings are LF on every platform.
    path.write_bytes(f"{json.dumps(report.to_dict(), indent=1)}\n".encode())


def check_mode(mode: str, root: Path, update: bool) -> bool:
    """Score one mode, print how it compares and, with ``update``, write its baseline."""
    path = baseline_path(root, mode)
    try:
        report = MODES[mode](root / EVALUATION)
    except KarazhanError as error:
        sys.stdout.write(f"retrieval: {mode}: {error}\n")
        return False
    comparison, problem = None, ""
    try:
        comparison = compare(load_report(path), report)
    except KarazhanError as error:
        problem = f'retrieval: {mode}: {error}; take a new baseline with "{UPDATE}"\n'
    sys.stdout.write(render_table(mode, report, comparison))
    if update:
        write_baseline(path, report)
        sys.stdout.write(f"retrieval: {mode}: baseline written to {path}\n")
        return True
    if comparison is None:
        sys.stdout.write(problem)
        return False
    passed, message = verdict(mode, comparison)
    sys.stdout.write(message)
    return passed


def main(arguments: Sequence[str] = (), root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--update", action="store_true", help="write the scores as the baselines")
    options = parser.parse_args(arguments)
    passed = [check_mode(mode, root, options.update) for mode in MODES]
    return 0 if all(passed) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
