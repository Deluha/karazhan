"""Print the SQLite library's version and compile options, as every CI job does.

``--expect VERSION`` fails unless the library is exactly that version, so the oldest-SQLite job
proves it runs on the minimum it claims to test.
"""

import argparse
import sqlite3
import sys
from collections.abc import Sequence


def compile_options() -> list[str]:
    with sqlite3.connect(":memory:") as connection:
        return [row[0] for row in connection.execute("PRAGMA compile_options")]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect", help="fail unless SQLite is exactly this version")
    args = parser.parse_args(argv)

    print(f"Python {sys.version.split()[0]} on {sys.platform}")
    print(f"SQLite {sqlite3.sqlite_version}")
    for option in compile_options():
        print(f"  {option}")
    if args.expect is not None and sqlite3.sqlite_version != args.expect:
        sys.stderr.write(f"expected SQLite {args.expect}, found {sqlite3.sqlite_version}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
