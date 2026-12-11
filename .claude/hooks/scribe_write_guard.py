"""PreToolUse hook of the scribe agent: refuse a write inside the repository.

The logic and its tests live in ``tools/agent_hooks.py``; this wrapper only finds it.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools import agent_hooks

if __name__ == "__main__":
    sys.exit(agent_hooks.scribe_write_guard())
