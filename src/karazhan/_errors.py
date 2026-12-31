"""The leaf every engine module shares: the typed errors the Opera renders as one line, how text is
made safe to show, and the version of the JSON documents."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

JSON_SCHEMA_VERSION = 1  # of the --json documents and the to_dict() of every result
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def reason(error: OSError) -> str:
    """Why a file system call failed, in the words of the operating system."""
    return error.strerror or str(error)


def is_utf8(text: str) -> bool:
    """Whether ``text`` encodes as UTF-8: a file name the system could not decode does not."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def printable(text: str, *, keep: str = "") -> str:
    """``text`` as it is safe to show: lone surrogates and control characters spelled out.

    A control character (escape, the C1 range, delete) in indexed text could drive the terminal it
    is printed on, so it shows as ``\\x1b``, the way a character the console cannot encode does.
    Those in ``keep`` stay as they are.
    """
    spelled = text.encode("utf-8", "backslashreplace").decode("utf-8")
    return _CONTROLS.sub(
        lambda m: m[0] if m[0] in keep else m[0].encode("unicode_escape").decode("ascii"), spelled
    )


@contextmanager
def running(doing: str, remedy: str = "") -> Iterator[None]:
    """Whatever a model raises in the block, as an error of one line: ``cannot {doing}: ...``,
    followed by ``remedy``. A ``KarazhanError`` passes: it names its own.
    """
    try:
        yield
    except KarazhanError:
        raise
    except Exception as error:  # onnxruntime's errors share no narrower base
        said = printable(" ".join(str(error).split()))
        if remedy:
            said = f"{said}; {remedy}"
        raise KarazhanError(f"cannot {doing}: {said}") from error


def size_text(size_bytes: int) -> str:
    """A size for a person: bytes, KiB or MiB."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024**2:
        return f"{size_bytes / 1024:.0f} KiB"
    return f"{size_bytes / 1024**2:.1f} MiB"


class KarazhanError(Exception):
    """Base of every failure Karazhan expects; the command line prints its message and exits 1."""


class TowerNotFoundError(KarazhanError):
    """No tower was found where one was looked for."""


class TowerExistsError(KarazhanError):
    """A tower already exists where one was to be created."""

    def __init__(self, directory: Path) -> None:
        super().__init__(f"a tower already exists in {directory}")


class TowerBusyError(KarazhanError):
    """Another process is using the tower."""


class UnsupportedSQLiteError(KarazhanError):
    """The SQLite library is older than Karazhan needs, or was built without FTS5."""


class ConfigError(KarazhanError):
    """The configuration file or an environment variable holds something not accepted."""


class ForeignFileError(KarazhanError):
    """A file where a tower should be is not a Karazhan tower."""


class TowerTooNewError(KarazhanError):
    """The tower was written by a newer Karazhan than this one."""


class TowerNeedsMigrationError(KarazhanError):
    """The tower's schema is older than this Karazhan's; ``karazhan migrate`` brings it up."""


class SourceNotFoundError(KarazhanError):
    """No source of that name is registered in the tower."""
