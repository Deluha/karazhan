"""The command line's entry point."""

from click.testing import CliRunner

from karazhan import __version__
from karazhan._cli import main


def test_version_prints_the_package_version() -> None:
    result = CliRunner().invoke(main, ["--version"])

    assert result.exit_code == 0
    assert result.output == f"karazhan {__version__}\n"
