"""PreToolUse hook of the scribe agent: refuse a write inside the repository.

The logic and its tests live in ``tools/agent_hooks.py``; this wrapper only finds it.
"""

import sys
from pathlib import Path

# The logic needs Python 3.10; an older python3 (macOS's own is 3.9) must not let the write through.
if sys.version_info < (3, 10):  # noqa: UP036 - this runs on whatever python3 the machine has
    sys.stderr.write("scribe: python3 is older than 3.10, so the guard cannot run; refused\n")
    sys.exit(2)

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

try:
    from tools import agent_hooks
except Exception as error:  # a guard that cannot load must refuse, not let the write through
    sys.stderr.write(f"scribe: the guard cannot load ({error!r}); refused\n")
    sys.exit(2)

if __name__ == "__main__":
    sys.exit(agent_hooks.scribe_write_guard())
