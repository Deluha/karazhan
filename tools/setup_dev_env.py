"""Set up the development environment: the one documented path.

Run ``python tools/setup_dev_env.py`` from anywhere in the repository. It needs ``uv`` on the PATH
(https://docs.astral.sh/uv/) and installs the locked development environment into ``.venv``.
"""

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    uv = shutil.which("uv")
    if uv is None:
        sys.stderr.write(
            "uv was not found on the PATH; install it from https://docs.astral.sh/uv/\n"
        )
        return 1
    sys.stderr.write("Installing the locked development environment with uv...\n")
    return subprocess.run([uv, "sync", "--locked"], cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
