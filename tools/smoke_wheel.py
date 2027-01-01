"""Smoke-test an installed Karazhan: ``VENV_PYTHON tools/smoke_wheel.py INSTALL --version X``.

Run it with the Python of an environment that holds the wheel alone (``core``) or with one extra
(``embeddings``, ``mcp``). It makes a library of one document in a temporary folder with the
``karazhan`` command installed beside that Python, and checks what the extra adds, or, for the wheel
alone, what is said to be missing. It uses the standard library only, makes no network call, and
exits 1 with one message at the first check that fails.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

DOCUMENT = "# Lighthouse\n\nThe lamp of the lighthouse turns all night.\n"
QUERY = "lighthouse lamp"
TIMEOUT = 60  # seconds that one command may take
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "smoke", "version": "1"},
    },
}


class SmokeError(Exception):
    """A check of the installed Karazhan failed."""


def expect(held: bool, what: str) -> None:
    if not held:
        raise SmokeError(what)


def parsed(answer: str, command: str, errors: str) -> Any:
    """``answer`` of ``command``, which must be JSON."""
    try:
        return json.loads(answer)
    except ValueError as error:
        raise SmokeError(
            f"{command} answered with what is not JSON, {answer[:200]!r}: {errors}"
        ) from error


class _Library:
    """The temporary folder the commands run in, and the environment they run with."""

    def __init__(self, folder: Path, install: str) -> None:
        self.folder = folder
        # Nothing of the caller's set-up counts: no tower, no setting and no pulled model.
        environment = {k: v for k, v in os.environ.items() if not k.startswith("KARAZHAN_")}
        environment["KARAZHAN_CACHE"] = str(folder / "cache")
        environment["ORT_DISABLE_TELEMETRY"] = "1"  # before anything imports onnxruntime
        if install == "embeddings":
            environment["KARAZHAN_EMBEDDING_MODEL"] = "hashing"  # needs no download
        self.environment = environment

    def run(self, command: Sequence[str], *, code: int = 0, given: str = "") -> tuple[str, str]:
        """Standard output and standard error of ``command``, which must exit with ``code``."""
        shown = " ".join(command)
        try:
            done = subprocess.run(
                command,
                cwd=self.folder,
                env=self.environment,
                input=given,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=TIMEOUT,
            )
        except subprocess.TimeoutExpired as error:
            said = error.stderr or ""  # bytes on POSIX, whatever the encoding asked for
            if isinstance(said, bytes):
                said = said.decode("utf-8", "replace")
            raise SmokeError(f"{shown} did not end within {TIMEOUT} s: {said}") from error
        expect(done.returncode == code, f"{shown} exited {done.returncode}: {done.stderr}")
        expect("Traceback" not in done.stderr, f"{shown}: {done.stderr}")
        return done.stdout, done.stderr

    def json(self, command: Sequence[str]) -> dict[str, Any]:
        output, errors = self.run([*command, "--json"])
        document: dict[str, Any] = parsed(output, " ".join(command), errors)
        return document


def smoke(install: str, version: str, karazhan: Sequence[str], folder: Path) -> None:
    """Check the ``karazhan`` command of an ``install`` of the wheel, in the empty ``folder``."""
    library = _Library(folder, install)
    said = library.run([*karazhan, "--version"])[0].strip()
    expect(said == f"karazhan {version}", f"--version says {said!r}, not karazhan {version}")
    library.run([sys.executable, "-c", "import karazhan; print(karazhan.__version__)"])

    (folder / "docs").mkdir()
    (folder / "docs" / "lighthouse.md").write_bytes(DOCUMENT.encode())
    library.run([*karazhan, "init"])
    library.run([*karazhan, "source", "add", "docs"])
    synced = library.json([*karazhan, "sync"])
    found = library.json([*karazhan, "search", QUERY])
    paths = [result["path"] for result in found["results"]]
    expect(paths == ["lighthouse.md"], f"search found {paths}, not the one document")

    if install == "core":
        errors = library.run([*karazhan, "serve"], code=1)[1]
        expect("karazhan[mcp]" in errors, f"serve does not name the mcp extra: {errors}")
        errors = library.run([*karazhan, "search", QUERY, "--mode", "vector"], code=1)[1]
        expect(
            "karazhan[embeddings]" in errors,
            f"vector search does not name the embeddings extra: {errors}",
        )
    elif install == "embeddings":
        library.run([sys.executable, "-c", "import onnxruntime, numpy"])
        embedding = synced["embedding"]
        expect(embedding is not None and embedding["vectors"] == 1, f"sync embedded {embedding}")
        mode = library.json([*karazhan, "search", QUERY, "--mode", "hybrid"])["mode"]
        expect(mode == "hybrid", f"a hybrid search ran as {mode}")
    else:
        # The input ends after the one request, and the server with it.
        output, errors = library.run([*karazhan, "serve"], given=json.dumps(INITIALIZE) + "\n")
        answers = [parsed(line, "serve", errors) for line in output.splitlines()]
        expect(len(answers) == 1, f"serve answered one request with {len(answers)} lines")
        name = answers[0].get("result", {}).get("serverInfo", {}).get("name")
        expect(name == "karazhan", f"serve answered {answers[0]}")


def main(arguments: Sequence[str] = ()) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("install", choices=["core", "embeddings", "mcp"])
    parser.add_argument("--version", required=True, help="the version the install must report")
    options = parser.parse_args(arguments)
    # Beside the Python that runs this, so never a karazhan found elsewhere on PATH.
    karazhan = shutil.which("karazhan", path=str(Path(sys.executable).parent))
    try:
        expect(karazhan is not None, f"no karazhan command beside {sys.executable}")
        with tempfile.TemporaryDirectory() as folder:
            smoke(options.install, options.version, [str(karazhan)], Path(folder))
    except SmokeError as error:
        sys.stderr.write(f"smoke test of the {options.install} install failed: {error}\n")
        return 1
    except (AttributeError, IndexError, KeyError, TypeError) as error:
        what = f"an answer has another shape than expected: {error!r}"
        sys.stderr.write(f"smoke test of the {options.install} install failed: {what}\n")
        return 1
    sys.stdout.write(f"smoke test of the {options.install} install passed\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
