"""tools/smoke_wheel.py, the check the build runs on each install of the wheel."""

import sys
from pathlib import Path

import pytest

from karazhan import __version__
from tools import smoke_wheel

# The command line as the wheel alone has it: the packages of both extras are not found, as if they
# were not installed.
ALONE = [
    sys.executable,
    "-c",
    """
import sys

class Hiding:
    def __init__(self, finder):
        self.finder = finder

    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("mcp", "numpy", "onnxruntime"):
            return None
        return self.finder.find_spec(name, path, target)

    def __getattr__(self, attribute):
        return getattr(self.finder, attribute)

sys.meta_path[:] = [Hiding(finder) for finder in sys.meta_path]
from karazhan._cli import main

main()
""",
]
INSTALLED = [sys.executable, "-m", "karazhan"]


def test_the_wheel_alone_says_which_extra_is_missing(tmp_path: Path) -> None:
    smoke_wheel.smoke("core", __version__, ALONE, tmp_path)


@pytest.mark.parametrize("install", ["embeddings", "mcp"])
def test_an_install_with_an_extra_passes(install: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert smoke_wheel.main([install, "--version", __version__]) == 0
    assert capsys.readouterr().out == f"smoke test of the {install} install passed\n"


def test_an_install_that_has_what_it_should_lack_fails(tmp_path: Path) -> None:
    with pytest.raises(smoke_wheel.SmokeError, match="serve exited 0"):
        smoke_wheel.smoke("core", __version__, INSTALLED, tmp_path)


def test_another_version_than_the_one_asked_for_fails(capsys: pytest.CaptureFixture[str]) -> None:
    assert smoke_wheel.main(["mcp", "--version", "0.0.0"]) == 1
    assert "not karazhan 0.0.0" in capsys.readouterr().err
