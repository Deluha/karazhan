"""Downloads, and the cache they go to: the one place Karazhan opens a network connection.

Only an explicit pull calls it: nothing downloads at import, index, search or test time.
"""

import hashlib
import os
import sys
import tempfile
from collections.abc import Callable
from http.client import HTTPException, HTTPMessage  # noqa: TID251 - this module downloads
from pathlib import Path
from typing import IO
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (  # noqa: TID251 - this module is the one that downloads
    HTTPRedirectHandler,
    Request,
    build_opener,
)

from karazhan._errors import KarazhanError, printable, reason

CACHE_ENV = "KARAZHAN_CACHE"
CHUNK_BYTES = 1 << 16
TIMEOUT_SECONDS = 60.0  # without a byte from the server


def cache_directory() -> Path:
    """Where pulled files are kept: ``KARAZHAN_CACHE``, else the platform's cache folder."""
    named = os.environ.get(CACHE_ENV)
    if named:
        try:
            return Path(named).resolve()
        except (OSError, RuntimeError) as error:  # no current directory left, or a link loop
            why = printable(str(error))
            raise KarazhanError(f"cannot use {CACHE_ENV}: {why}") from error
    # A variable, not sys.platform itself: mypy would call the other branches unreachable.
    platform = sys.platform
    try:
        if platform == "win32":
            local = os.environ.get("LOCALAPPDATA")
            base = Path(local) if local else Path.home() / "AppData" / "Local"
        elif platform == "darwin":
            base = Path.home() / "Library" / "Caches"
        else:
            # The XDG specification says to ignore a relative path.
            named = os.environ.get("XDG_CACHE_HOME", "")
            base = Path(named) if Path(named).is_absolute() else Path.home() / ".cache"
    except RuntimeError as error:  # Path.home() found none
        raise KarazhanError(f"no home directory for the cache; set {CACHE_ENV}") from error
    return base / "karazhan"


def pull_into_place(
    target: Path, is_whole: Callable[[Path], bool], what: str, build: Callable[[Path], Path]
) -> Path:
    """The folder ``target``, made by ``build`` unless it is already whole.

    ``build`` is given an empty folder beside the target and returns the folder to move there. The
    move comes last, so an interrupted pull leaves nothing that looks whole.
    """
    if is_whole(target):
        return target
    try:
        if os.path.lexists(target):
            if is_whole(target):  # another pull finished since the check above
                return target
            raise KarazhanError(f"{target} is not a whole {what}; remove it and pull again")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=f".{target.name}-", dir=target.parent, ignore_cleanup_errors=True
        ) as scratch:
            built = build(Path(scratch))
            try:
                os.replace(built, target)
            except OSError:
                if not is_whole(target):  # else another pull got there first
                    raise
    except OSError as error:
        raise KarazhanError(f"cannot write {target}: {reason(error)}") from error
    return target


class _Redirects(HTTPRedirectHandler):
    """Redirects to the web only, and to https only from an https address."""

    def redirect_request(
        self,
        req: Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> Request | None:
        secure = urlsplit(req.full_url).scheme == "https"
        allowed = ("https",) if secure else ("https", "http")
        if urlsplit(newurl).scheme not in allowed:
            fp.close()
            wanted = " or ".join(allowed)
            raise URLError(f"redirected to {newurl}, which is not an {wanted} address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url: str, sha256: str, size: int, destination: Path) -> None:
    """Fetch ``url`` into ``destination``: ``size`` bytes with that SHA-256, or no file at all.

    The bytes are streamed into a file beside it, which is moved into place only when they are all
    there and right, and deleted otherwise; a server that sends more is cut off.
    """
    if urlsplit(url).scheme not in ("https", "http"):
        raise KarazhanError(f"{url} is not an http or https URL")
    partial: Path | None = None
    try:
        handle, name = tempfile.mkstemp(suffix=".part", dir=destination.parent)
        partial = Path(name)
        digest, received = hashlib.sha256(), 0
        with (
            open(handle, "wb") as output,
            build_opener(_Redirects).open(url, timeout=TIMEOUT_SECONDS) as response,
        ):
            while chunk := response.read(CHUNK_BYTES):
                received += len(chunk)
                if received > size:
                    raise KarazhanError(
                        f"{url} sent more than the {size} bytes expected; nothing was kept"
                    )
                digest.update(chunk)
                output.write(chunk)
        if received < size:
            raise KarazhanError(
                f"{url} ended after {received} of {size} bytes; nothing was kept, try again"
            )
        if digest.hexdigest() != sha256:
            raise KarazhanError(f"{url} does not match its checksum; nothing was kept")
        os.replace(partial, destination)
    except (OSError, HTTPException, ValueError) as error:  # ValueError: a malformed proxy or host
        # A URLError wraps the cause in its reason; an HTTPError says more as a whole.
        why: object = error
        if isinstance(error, URLError) and not isinstance(error, HTTPError):
            why = error.reason
        # The server, or a proxy, chose some of these words: one line, nothing for the terminal.
        said = printable(" ".join(str(why).split()))
        raise KarazhanError(f"cannot download {url}: {said}") from error
    finally:
        if partial is not None:
            partial.unlink(missing_ok=True)
