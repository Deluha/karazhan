"""Chess Event's regression gate:
``python tools/check_retrieval.py [--update [--accept-drop MODE]...]``.

Scores the bundled set (``tests/evaluation``) and compares each mode of search with its committed
baseline. A mode fails when its overall nDCG at 10 or recall at 10 is significantly worse
(``ROADMAP.md``, *Measured retrieval*), or when its baseline is missing or was made from another
set or mode. A stratum's scores are shown, not gated. The vector and hybrid modes are scored with
the hashing embedder, which needs no download: they guard the plumbing, the chunker, what is
embedded and the fusion, not the real model. ``--update`` writes the current scores as the
baselines, but not over a higher score of the same set unless ``--accept-drop`` names the mode; a
baseline that is kept leaves the others written (``CONTRIBUTING.md`` says when a baseline moves).
Prints a table and one line per problem for each mode, and exits 1 when there is a problem. The
advice of a mode that passes goes to standard error, which ``tools/verify.py`` shows.
"""

import argparse
import functools
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from karazhan import EvalComparison, EvalReport, KarazhanError, compare
from karazhan._aran import NONE
from karazhan._benchmarks import score_set
from karazhan._chess import OVERALL, load_report
from karazhan._embedders import HashingEmbedder

ROOT = Path(__file__).resolve().parent.parent
EVALUATION = Path("tests", "evaluation")
# Each mode of search and how the bundled set is scored with it. A later phase adds its own. The
# embedder is named here and nothing reranks, whatever the environment says. A lexical evaluation
# embeds nothing, with any model.
MODES: dict[str, Callable[[Path], EvalReport]] = {
    mode: functools.partial(score_set, mode=mode, model=HashingEmbedder.name, reranker=NONE)
    for mode in ("lexical", "vector", "hybrid")
}
GATED = ("ndcg_at_10", "recall_at_10")
UPDATE = "python tools/check_retrieval.py --update"
ACCEPT_DROP = f"{UPDATE} --accept-drop"  # the mode whose drop is accepted follows


def baseline_path(root: Path, mode: str) -> Path:
    return root / EVALUATION / f"baseline-{mode}.json"


def render_table(mode: str, report: EvalReport, comparison: EvalComparison | None) -> str:
    """nDCG at 10 of each stratum and the gated metrics overall, beside the baseline's if any."""
    rows = [
        (name, "ndcg_at_10", scores.ndcg_at_10, comparison and comparison.strata.get(name))
        for name, scores in report.strata.items()
    ]
    rows += [
        (OVERALL, metric, getattr(report.overall, metric), comparison and comparison.overall)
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


def verdict(mode: str, comparison: EvalComparison, lower: Sequence[str]) -> tuple[bool, str]:
    """Whether the mode passes, and what to say about its gated metrics, of which ``lower`` fell."""
    problems = [
        f"retrieval: {mode} {metric} is significantly worse than its baseline:"
        f" {found.before:.4f} to {found.after:.4f} (difference {found.difference:+.4f},"
        f" 95 % interval {found.low:+.4f} to {found.high:+.4f}); a significant drop needs the"
        f' owner\'s sign-off (ROADMAP.md, "Measured retrieval"), and with it run'
        f' "{ACCEPT_DROP} {mode}"\n'
        for metric, found in comparison.overall.items()
        if metric in GATED and found.worse
    ]
    if problems:
        return False, "".join(problems)
    better = [metric for metric in GATED if comparison.overall[metric].better]
    if not better:
        return True, ""
    advice = f'; keep the gain with "{UPDATE}"'
    if lower:
        advice = (
            f', but {" and ".join(lower)} is lower, so "{UPDATE}" will refuse;'
            f' "{ACCEPT_DROP} {mode}" needs the maintainer\'s sign-off'
        )
    return True, (
        f"retrieval: {mode} {' and '.join(better)} significantly better than the baseline{advice}\n"
    )


def write_baseline(path: Path, report: EvalReport) -> None:
    # As bytes, so that the line endings are LF on every platform.
    path.write_bytes(f"{json.dumps(report.to_dict(), indent=1)}\n".encode())


def check_mode(mode: str, root: Path, update: bool, accept_drop: bool) -> bool:
    """Score one mode, print how it compares and, with ``update``, write its baseline."""
    path = baseline_path(root, mode)
    try:
        report = MODES[mode](root / EVALUATION)
    except KarazhanError as error:
        sys.stdout.write(f"retrieval: {mode}: {error}\n")
        return False
    comparison, problem = None, ""
    try:
        baseline = load_report(path)
        if baseline.mode != mode:
            raise KarazhanError(f"the baseline is of the mode {baseline.mode!r}, not {mode!r}")
        comparison = compare(baseline, report)
    except KarazhanError as error:
        problem = f'retrieval: {mode}: {error}; take a new baseline with "{UPDATE}"\n'
    sys.stdout.write(render_table(mode, report, comparison))
    passed, lower = False, []
    if comparison is not None:
        if not comparison.overall:
            sys.stdout.write(
                f"retrieval: {mode}: no question of the set has an answer, so there are no scores"
                " to compare\n"
            )
            return False
        lower = [metric for metric in GATED if comparison.overall[metric].difference < 0]
        passed, message = verdict(mode, comparison, lower)
        (sys.stderr if passed else sys.stdout).write(message)
    elif not update:
        sys.stdout.write(problem)
    if not update:
        return passed
    if lower and not accept_drop:
        sys.stdout.write(
            f"retrieval: {mode}: baseline not written, as {' and '.join(lower)} would go down;"
            " it stays, so that small losses add up (CONTRIBUTING.md); with the maintainer's"
            f' sign-off run "{ACCEPT_DROP} {mode}"\n'
        )
        return False
    write_baseline(path, report)
    sys.stdout.write(f"retrieval: {mode}: baseline written to {path}\n")
    return True


def main(arguments: Sequence[str] = (), root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--update", action="store_true", help="write the scores as the baselines")
    parser.add_argument(
        "--accept-drop",
        action="append",
        choices=list(MODES),
        default=[],
        metavar="MODE",
        help="with --update, write MODE's even when a score went down: a drop that is signed off;"
        " give it once for each mode",
    )
    options = parser.parse_args(arguments)
    if options.accept_drop and not options.update:
        parser.error("--accept-drop goes with --update")
    passed = [check_mode(mode, root, options.update, mode in options.accept_drop) for mode in MODES]
    return 0 if all(passed) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
