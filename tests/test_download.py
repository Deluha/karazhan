"""Downloads: checked by size and checksum, all or nothing, and the cache they go to."""

import hashlib
import os
import sys
from pathlib import Path

import pytest

from karazhan import KarazhanError
from karazhan._download import cache_directory, download
from tests._sets import serving

CONTENT = b"twelve bytes" * 10_000
SHA256 = hashlib.sha256(CONTENT).hexdigest()


def test_a_download_that_matches_is_put_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with serving({"file": CONTENT}, monkeypatch) as url:
        download(f"{url}file", SHA256, len(CONTENT), tmp_path / "file")

    assert (tmp_path / "file").read_bytes() == CONTENT
    assert [path.name for path in tmp_path.iterdir()] == ["file"]


@pytest.mark.parametrize(
    ("name", "sha256", "size", "message"),
    [
        ("file", "0" * 64, len(CONTENT), "does not match its checksum"),
        ("file", SHA256, len(CONTENT) - 1, "sent more than"),
        ("file", SHA256, len(CONTENT) + 1, "ended after"),
        ("gone", SHA256, len(CONTENT), "cannot download .*HTTP Error 404"),
    ],
)
def test_a_download_that_does_not_match_leaves_nothing(
    name: str,
    sha256: str,
    size: int,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with (
        serving({"file": CONTENT}, monkeypatch) as url,
        pytest.raises(KarazhanError, match=message),
    ):
        download(f"{url}{name}", sha256, size, tmp_path / "file")

    assert list(tmp_path.iterdir()) == []


def test_a_server_that_cannot_be_reached_is_a_karazhan_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with serving({}, monkeypatch) as url:
        pass  # closed again: nothing listens there

    with pytest.raises(KarazhanError, match="cannot download"):
        download(f"{url}file", SHA256, len(CONTENT), tmp_path / "file")

    assert list(tmp_path.iterdir()) == []


def test_only_http_and_https_are_fetched(tmp_path: Path) -> None:
    with pytest.raises(KarazhanError, match="not an http or https URL"):
        download((tmp_path / "x").as_uri(), SHA256, 1, tmp_path / "file")


def test_an_interrupted_download_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(source: str, destination: str) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", interrupt)

    with serving({"file": CONTENT}, monkeypatch) as url, pytest.raises(KeyboardInterrupt):
        download(f"{url}file", SHA256, len(CONTENT), tmp_path / "file")

    assert list(tmp_path.iterdir()) == []


def test_the_cache_is_where_the_variable_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KARAZHAN_CACHE", str(tmp_path))

    assert cache_directory() == tmp_path.resolve()


@pytest.mark.parametrize(
    ("platform", "variable", "below_home"),
    [
        ("linux", "XDG_CACHE_HOME", (".cache",)),
        ("darwin", None, ("Library", "Caches")),
        ("win32", "LOCALAPPDATA", ("AppData", "Local")),
    ],
)
def test_the_cache_is_the_platforms_own(
    platform: str,
    variable: str | None,
    below_home: tuple[str, ...],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("KARAZHAN_CACHE", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    assert cache_directory() == tmp_path.joinpath(*below_home, "karazhan")
    if variable:
        monkeypatch.setenv(variable, str(tmp_path / "chosen"))
        assert cache_directory() == tmp_path / "chosen" / "karazhan"


def test_without_a_home_the_cache_asks_for_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    def none() -> Path:
        raise RuntimeError("no home")

    monkeypatch.delenv("KARAZHAN_CACHE", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setattr(Path, "home", none)

    with pytest.raises(KarazhanError, match="set KARAZHAN_CACHE"):
        cache_directory()
