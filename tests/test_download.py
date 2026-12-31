"""Downloads: checked by size and checksum, all or nothing, and the cache they go to."""

import hashlib
import io
import os
import sys
from http.client import HTTPMessage  # noqa: TID251 - a redirect handler takes the headers
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request  # noqa: TID251 - a redirect handler takes the request

import pytest

from karazhan import KarazhanError
from karazhan._download import _Redirects, cache_directory, download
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


def redirect(to: str) -> tuple[int, str, dict[str, str]]:
    return 302, "Found", {"Location": to}


def refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: tuple[int, str, dict[str, str]],
) -> str:
    """The error of a download that the server answers with ``answer``, which must leave nothing."""
    with (
        serving({}, monkeypatch, {"file": answer}) as url,
        pytest.raises(KarazhanError, match="cannot download") as caught,
    ):
        download(f"{url}file", SHA256, len(CONTENT), tmp_path / "file")
    assert list(tmp_path.iterdir()) == []
    return str(caught.value)


def test_a_redirect_on_the_web_is_followed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with serving({"file": CONTENT}, monkeypatch, {"moved": redirect("/file")}) as url:
        download(f"{url}moved", SHA256, len(CONTENT), tmp_path / "file")

    assert (tmp_path / "file").read_bytes() == CONTENT


def test_a_redirect_off_the_web_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = refused(tmp_path, monkeypatch, redirect("ftp://127.0.0.1:1/x"))

    assert "redirected to ftp://127.0.0.1:1/x, which is not an https or http address" in said


def follow(source: str, target: str) -> Request | None:
    """What the redirect handler makes of a redirect from ``source`` to ``target``."""
    return _Redirects().redirect_request(
        Request(source),  # noqa: S310 - nothing is opened
        io.BytesIO(),
        302,
        "Found",
        HTTPMessage(),
        target,
    )


def test_a_redirect_from_https_stays_on_https() -> None:
    with pytest.raises(URLError, match="which is not an https address"):
        follow("https://example.org/a", "http://example.org/b")

    followed = follow("https://example.org/a", "https://example.org/b")
    assert followed is not None
    assert followed.full_url == "https://example.org/b"


def test_a_redirect_to_a_malformed_address_is_a_karazhan_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "Invalid IPv6 URL" in refused(tmp_path, monkeypatch, redirect("http://[bad/x"))


def test_a_malformed_proxy_is_a_karazhan_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.setenv("http_proxy", "http:/proxy:3128")

    with pytest.raises(KarazhanError, match=r"cannot download .*proxy URL with no authority"):
        download("http://127.0.0.1:1/file", SHA256, len(CONTENT), tmp_path / "file")

    assert list(tmp_path.iterdir()) == []


def test_the_servers_words_cannot_drive_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = refused(tmp_path, monkeypatch, (404, "\x1b[2Jgone\x07", {}))

    assert said.endswith("HTTP Error 404: \\x1b[2Jgone\\x07")
    assert said.isprintable()


def test_a_failure_of_several_lines_is_told_in_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = refused(tmp_path, monkeypatch, redirect("/file"))  # to itself, for ever

    assert "infinite loop. The last 30x error message was: Found" in said
    assert "\n" not in said


@pytest.mark.parametrize(
    "error", [RuntimeError("Symlink loop from there"), FileNotFoundError("no current directory")]
)
def test_a_cache_variable_that_cannot_be_resolved_is_a_karazhan_error(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(path: Path, strict: bool = False) -> Path:
        raise error

    monkeypatch.setenv("KARAZHAN_CACHE", "somewhere")
    monkeypatch.setattr(Path, "resolve", fail)

    with pytest.raises(KarazhanError, match=f"cannot use KARAZHAN_CACHE: {error}"):
        cache_directory()
