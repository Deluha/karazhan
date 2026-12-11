"""PostToolUse hook: ruff and the convention checker on the Python file an edit just changed.

The logic and its tests live in ``tools/agent_hooks.py``; this wrapper only finds it.
"""

import sys
from pathlib import Path

# The logic needs Python 3.10; with an older python3 (macOS's own is 3.9) the hook checks nothing.
if sys.version_info < (3, 10):  # noqa: UP036 - this runs on whatever python3 the machine has
    sys.exit(0)

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools import agent_hooks

if __name__ == "__main__":
    sys.exit(agent_hooks.post_edit_check())
