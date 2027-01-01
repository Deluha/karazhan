"""Shared test set-up: the whole test session runs offline.

Scope rule "Local and offline": no network call at test time. ``pytest_configure`` installs a guard
before collection, so imports, collection and fixtures of every scope are covered: resolving a host
name, connecting to or sending a datagram to an address other than this machine raises
``NetworkBlockedError``. Loopback and Unix sockets stay allowed: asyncio needs them for its own
plumbing on some platforms.

The patches see Python's ``socket`` module only, not what native code opens. onnxruntime, which the
tests of the embedder load, would report by its telemetry: ``ORT_DISABLE_TELEMETRY`` switches that
off, set before any test module imports it, and child processes inherit it.

Known gaps: on Windows, asyncio's proactor event loop connects through ``_overlapped`` and bypasses
``socket.connect``; a module that bound a socket function to its own name before start-up (``from
socket import getaddrinfo``) keeps the real one. The lint ban on network modules in the package is
the other half of the guard.
"""

import ipaddress
import itertools
import os
import socket  # noqa: TID251 - the offline guard has to patch the socket module itself
import sys
from typing import Any

import pytest
from hypothesis import settings

settings.register_profile("karazhan", deadline=None)
settings.load_profile("karazhan")

_LOCAL_NAMES = frozenset({"localhost", "localhost.localdomain", ""})
_guard = pytest.MonkeyPatch()
_caches = itertools.count()


class NetworkBlockedError(RuntimeError):
    """A test tried to reach the network."""


def _is_local(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", errors="replace")
    if not isinstance(host, str):
        return False
    if host.lower() in _LOCAL_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _check_host(host: object) -> None:
    if host is not None and not _is_local(host):
        raise NetworkBlockedError(f"tests run offline; blocked a lookup of {host!r}")


def _check_address(address: object) -> None:
    if isinstance(address, (str, bytes)):  # a Unix socket path
        return
    if isinstance(address, tuple) and address and _is_local(address[0]):
        return
    raise NetworkBlockedError(f"tests run offline; blocked a connection to {address!r}")


def _install_guard(patch: pytest.MonkeyPatch) -> None:
    real = socket.socket
    real_connect, real_connect_ex = real.connect, real.connect_ex
    real_sendto = real.sendto
    real_getaddrinfo, real_gethostbyname = socket.getaddrinfo, socket.gethostbyname
    real_gethostbyname_ex, real_gethostbyaddr = socket.gethostbyname_ex, socket.gethostbyaddr
    real_getnameinfo = socket.getnameinfo

    def connect(self: socket.socket, address: Any) -> None:
        _check_address(address)
        real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        _check_address(address)
        return real_connect_ex(self, address)

    def sendto(self: socket.socket, data: Any, *args: Any) -> int:
        _check_address(args[-1])
        return real_sendto(self, data, *args)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        _check_host(host)
        return real_getaddrinfo(host, *args, **kwargs)

    def gethostbyname(host: str) -> str:
        _check_host(host)
        return real_gethostbyname(host)

    def gethostbyname_ex(host: str) -> Any:
        _check_host(host)
        return real_gethostbyname_ex(host)

    def gethostbyaddr(host: str) -> Any:
        _check_host(host)
        return real_gethostbyaddr(host)

    def getnameinfo(address: Any, flags: int) -> Any:
        _check_address(address)
        return real_getnameinfo(address, flags)

    patch.setattr(real, "connect", connect)
    patch.setattr(real, "connect_ex", connect_ex)
    patch.setattr(real, "sendto", sendto)
    if sys.platform != "win32":  # Windows sockets have no sendmsg
        real_sendmsg = real.sendmsg

        def sendmsg(self: socket.socket, buffers: Any, *args: Any) -> int:
            if len(args) >= 3 and args[2] is not None:
                _check_address(args[2])
            return real_sendmsg(self, buffers, *args)

        patch.setattr(real, "sendmsg", sendmsg)
    patch.setattr(socket, "getaddrinfo", getaddrinfo)
    patch.setattr(socket, "gethostbyname", gethostbyname)
    patch.setattr(socket, "gethostbyname_ex", gethostbyname_ex)
    patch.setattr(socket, "gethostbyaddr", gethostbyaddr)
    patch.setattr(socket, "getnameinfo", getnameinfo)


@pytest.fixture(autouse=True)
def _no_inherited_git_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    """Git in a test acts on the repository it names, never on the one running the tests.

    A git hook exports ``GIT_DIR`` and related variables (pre-push in a linked worktree does), and a
    test that runs git in a scratch repository would otherwise commit into the caller's repository.
    """
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)


@pytest.fixture(autouse=True)
def _no_tower_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """A tower is found where the test puts it, never where the caller's environment points."""
    monkeypatch.delenv("KARAZHAN_TOWER", raising=False)
    monkeypatch.delenv("KARAZHAN_JOURNAL_MODE", raising=False)
    monkeypatch.delenv("KARAZHAN_RERANKER", raising=False)


@pytest.fixture(autouse=True)
def _no_pulled_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """No test finds a developer's pulled or chosen embedding model: the cache is a folder that
    is not there, and each test has its own.
    """
    monkeypatch.delenv("KARAZHAN_EMBEDDING_MODEL", raising=False)
    cache = tmp_path_factory.getbasetemp() / f"cache-{next(_caches)}"
    monkeypatch.setenv("KARAZHAN_CACHE", str(cache))


def pytest_configure(config: pytest.Config) -> None:
    _install_guard(_guard)
    _guard.setenv("ORT_DISABLE_TELEMETRY", "1")
    # Here, not in a fixture: a fixture of a module syncs before those of a test run.
    _guard.delenv("KARAZHAN_MAX_FILE_SIZE", raising=False)


def pytest_unconfigure(config: pytest.Config) -> None:
    _guard.undo()
