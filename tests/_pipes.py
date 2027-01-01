"""A server process driven over its pipes, as an MCP client drives ``karazhan serve``."""

import json
import subprocess
import sys
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

TIMEOUT = 60  # seconds that a process may take before a test gives up on it

INITIALIZE = {
    "protocolVersion": "2025-11-25",
    "capabilities": {},
    "clientInfo": {"name": "test", "version": "1"},
}


def send(stream: IO[bytes], number: int | None, method: str, params: dict[str, Any]) -> None:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
    if number is not None:
        message["id"] = number
    stream.write((json.dumps(message) + "\n").encode())
    stream.flush()


@contextmanager
def serving(arguments: Sequence[str], cwd: Path | None = None) -> Iterator[subprocess.Popen[bytes]]:
    """This Python run with ``arguments``, its streams piped, killed if it takes too long."""
    with subprocess.Popen(  # noqa: S603
        [sys.executable, *arguments],
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:
        watchdog = threading.Timer(TIMEOUT, process.kill)
        watchdog.start()
        try:
            yield process
        finally:
            watchdog.cancel()
            process.kill()  # nothing to do for one that has ended
