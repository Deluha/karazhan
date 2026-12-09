"""Set up the development environment: the one documented path.

Run ``python tools/setup_dev_env.py`` from anywhere in the repository. It needs ``uv`` on the PATH
(https://docs.astral.sh/uv/), installs the locked development environment into ``.venv`` and
installs the git hooks of ``.pre-commit-config.yaml``.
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
    synced = subprocess.run([uv, "sync", "--locked"], cwd=ROOT, check=False)
    if synced.returncode != 0:
        return synced.returncode
    if not (ROOT / ".git").exists():
        sys.stderr.write("Not a git checkout: skipping the git hooks.\n")
        return 0
    sys.stderr.write("Installing the git hooks...\n")
    hooks = subprocess.run([uv, "run", "--locked", "pre-commit", "install"], cwd=ROOT, check=False)
    return hooks.returncode


if __name__ == "__main__":
    sys.exit(main())
