"""The offline guard in conftest.py: a test that reaches the network fails."""

import socket  # noqa: TID251 - these tests exercise the offline guard

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.conftest import NetworkBlockedError


def test_resolving_a_public_host_is_blocked() -> None:
    with pytest.raises(NetworkBlockedError):
        socket.getaddrinfo("example.com", 443)


def test_connecting_to_a_public_address_is_blocked() -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
        pytest.raises(NetworkBlockedError),
    ):
        sock.connect(("192.0.2.1", 443))


def test_create_connection_is_blocked() -> None:
    with pytest.raises(NetworkBlockedError):
        socket.create_connection(("example.com", 80), timeout=1)


def test_loopback_stays_reachable() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
            assert client.connect_ex(server.getsockname()) == 0


@given(st.ip_addresses(v=4).filter(lambda ip: not ip.is_loopback))
def test_every_non_loopback_ipv4_address_is_blocked(address: object) -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
        pytest.raises(NetworkBlockedError),
    ):
        sock.connect_ex((str(address), 9))
