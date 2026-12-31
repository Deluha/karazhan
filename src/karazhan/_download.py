"""Downloads, and the cache they go to: the one place Karazhan opens a network connection.

Only an explicit pull calls it: nothing downloads at import, index, search or test time.
"""

import hashlib
import os
import sys
import tempfile
from http.client import HTTPException  # noqa: TID251 - this module is the one that downloads
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import urlopen  # noqa: TID251 - this module is the one that downloads

from karazhan._errors import KarazhanError

CACHE_ENV = "KARAZHAN_CACHE"
CHUNK_BYTES = 1 << 16
TIMEOUT_SECONDS = 60.0  # without a byte from the server


def cache_directory() -> Path:
    """Where pulled files are kept: ``KARAZHAN_CACHE``, else the platform's cache folder."""
    named = os.environ.get(CACHE_ENV)
    if named:
        return Path(named).resolve()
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
            urlopen(url, timeout=TIMEOUT_SECONDS) as response,  # noqa: S310 - scheme checked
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
    except (OSError, HTTPException) as error:
        # A URLError wraps the cause in its reason; an HTTPError says more as a whole.
        why: object = error
        if isinstance(error, URLError) and not isinstance(error, HTTPError):
            why = error.reason
        raise KarazhanError(f"cannot download {url}: {why}") from error
    finally:
        if partial is not None:
            partial.unlink(missing_ok=True)
