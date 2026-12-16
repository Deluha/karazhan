"""Check that docs move with the code: ``python tools/check_docs_sync.py [--base REF]``.

Hard rule 7. For the commits on this branch since it left ``--base`` (default ``origin/main``, then
``main``), a commit that changes a documented area needs that area's doc changed somewhere in the
same range. A commit whose message has ``[skip-docs]`` on a line of its own is exempt.

Without a base it can find, or one with no common ancestor in the history at hand (a shallow
clone), it reports that and passes, unless
``--require-base`` is given: the ``ci-docs-sync`` job passes it with the pull request's base.
Prints one line per problem and exits 1 when there is any.
"""

import argparse
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Each documented area, by path prefix, and the doc that moves with it. A phase that documents a new
# area adds it here.
DOCUMENTED_AREAS: dict[str, str] = {"src/karazhan/": "README.md"}
DEFAULT_BASES = ("origin/main", "main")
SKIP_MARKER = "[skip-docs]"


def git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],  # noqa: S607
        cwd=root,
        capture_output=True,
        encoding="utf-8",
        check=True,
    )
    return completed.stdout


def resolve(root: Path, ref: str) -> str | None:
    try:
        return git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
    except subprocess.CalledProcessError:
        return None


def areas_of(files: Sequence[str]) -> set[str]:
    return {area for area in DOCUMENTED_AREAS for name in files if name.startswith(area)}


def common_ancestor(root: Path, base: str) -> str | None:
    """Where this branch left ``base``, or None in a shallow clone or an unrelated history."""
    try:
        return git(root, "merge-base", base, "HEAD").strip()
    except subprocess.CalledProcessError:
        return None


def check_range(root: Path, start: str) -> list[str]:
    """The documented areas changed since ``start`` without their doc, skipped commits aside."""
    commits = git(root, "rev-list", "--no-merges", f"{start}..HEAD").split()
    needed: dict[str, list[str]] = {}
    for commit in commits:
        message = git(root, "log", "-1", "--format=%B", commit)
        if any(line.strip() == SKIP_MARKER for line in message.splitlines()):
            continue
        files = git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", commit).split(
            "\0"
        )
        for area in areas_of(files):
            needed.setdefault(area, []).append(commit[:12])
    changed = set(git(root, "diff", "--name-only", "-z", start, "HEAD").split("\0"))
    return [
        f"{area}: changed by {', '.join(found)} but {DOCUMENTED_AREAS[area]} did not move;"
        f" update it, or put {SKIP_MARKER} on its own line in the commit body (hard rule 7)"
        for area, found in sorted(needed.items())
        if DOCUMENTED_AREAS[area] not in changed
    ]


def main(arguments: Sequence[str] = (), root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--base", help="the branch or commit the change starts from")
    parser.add_argument("--require-base", action="store_true", help="fail when the base is missing")
    options = parser.parse_args(arguments)
    candidates = (options.base,) if options.base else DEFAULT_BASES
    base = next((ref for ref in candidates if resolve(root, ref)), None)
    if base is None:
        sys.stdout.write(
            f"docs-sync: no base found among {', '.join(candidates)}; nothing checked\n"
        )
        return 1 if options.require_base else 0
    start = common_ancestor(root, base)
    if start is None:
        sys.stdout.write(f"docs-sync: no common ancestor with {base}; nothing checked\n")
        return 1 if options.require_base else 0
    problems = check_range(root, start)
    for problem in problems:
        sys.stdout.write(problem + "\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
