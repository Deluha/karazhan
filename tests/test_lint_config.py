"""pyproject.toml's lint configuration: what a file-wide exemption would switch off."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_no_per_file_ignore_lifts_the_import_ban() -> None:
    """TID251 bans the network modules too; a file opts out of one import, on its line."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    ignores = config["tool"]["ruff"]["lint"]["per-file-ignores"]

    assert {glob for glob, codes in ignores.items() if "TID251" in codes} == set()


def test_the_store_and_the_network_modules_are_banned() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    banned = config["tool"]["ruff"]["lint"]["flake8-tidy-imports"]["banned-api"]

    assert {"sqlite3", "_sqlite3", "socket", "http.client", "urllib.request"} <= set(banned)
