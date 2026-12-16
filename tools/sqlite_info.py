"""Print the SQLite library's version and compile options, as every CI job does.

``--expect VERSION`` fails unless the library is exactly that version, so the oldest-SQLite job
proves it runs on the minimum it claims to test. ``--require OPTION`` fails unless the library was
compiled with that option (for example ``ENABLE_FTS5``, which the full-text index needs).
"""

import argparse
import sqlite3  # noqa: TID251 - this script reports on the SQLite library itself
import sys
from collections.abc import Sequence
from contextlib import closing


def compile_options() -> list[str]:
    with closing(sqlite3.connect(":memory:")) as connection:
        return [row[0] for row in connection.execute("PRAGMA compile_options")]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect", help="fail unless SQLite is exactly this version")
    parser.add_argument(
        "--require",
        action="append",
        default=[],
        metavar="OPTION",
        help="fail unless SQLite was compiled with this option; may be repeated",
    )
    args = parser.parse_args(argv)

    print(f"Python {sys.version.split()[0]} on {sys.platform}")
    print(f"SQLite {sqlite3.sqlite_version}")
    options = compile_options()
    for option in options:
        print(f"  {option}")
    failed = False
    if args.expect is not None and sqlite3.sqlite_version != args.expect:
        sys.stderr.write(f"expected SQLite {args.expect}, found {sqlite3.sqlite_version}\n")
        failed = True
    for missing in sorted(set(args.require) - set(options)):
        sys.stderr.write(f"SQLite was not compiled with {missing}\n")
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
