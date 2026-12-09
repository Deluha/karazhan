"""Shared fixtures: every test runs offline.

Scope rule "Local and offline": no network call at test time. The autouse fixture below makes
any attempt to resolve or reach a host other than this machine raise, so "offline" is tested, not
promised.
Loopback and Unix sockets stay allowed: asyncio needs them for its own plumbing on some platforms.
"""

import ipaddress
import socket  # noqa: TID251 - the offline guard has to patch the socket module itself
from typing import Any

import pytest
from hypothesis import settings

settings.register_profile("karazhan", deadline=None)
settings.load_profile("karazhan")

_LOCAL_NAMES = frozenset({"localhost", "localhost.localdomain", ""})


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


def _check_address(address: object) -> None:
    if isinstance(address, (str, bytes)):  # a Unix socket path
        return
    if isinstance(address, tuple) and address and _is_local(address[0]):
        return
    raise NetworkBlockedError(f"tests run offline; blocked a connection to {address!r}")


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def connect(self: socket.socket, address: Any) -> None:
        _check_address(address)
        real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        _check_address(address)
        return real_connect_ex(self, address)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None and not _is_local(host):
            raise NetworkBlockedError(f"tests run offline; blocked a lookup of {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
