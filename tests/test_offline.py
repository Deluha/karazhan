"""The offline guard in conftest.py: a test that reaches the network fails."""

import socket  # noqa: TID251 - these tests exercise the offline guard

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.conftest import NetworkBlockedError

NON_LOOPBACK_IPV4 = st.ip_addresses(v=4).filter(lambda ip: not ip.is_loopback)


def test_resolving_a_public_host_is_blocked() -> None:
    with pytest.raises(NetworkBlockedError):
        socket.getaddrinfo("example.com", 443)


@pytest.mark.parametrize(
    "lookup", [socket.gethostbyname, socket.gethostbyname_ex, socket.gethostbyaddr]
)
def test_legacy_lookups_are_blocked(lookup: object) -> None:
    with pytest.raises(NetworkBlockedError):
        lookup("example.com")  # type: ignore[operator]


def test_reverse_lookup_of_a_public_address_is_blocked() -> None:
    with pytest.raises(NetworkBlockedError):
        socket.getnameinfo(("192.0.2.1", 80), 0)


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


@given(NON_LOOPBACK_IPV4)
def test_no_tcp_connection_reaches_a_non_loopback_address(address: object) -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock,
        pytest.raises(NetworkBlockedError),
    ):
        sock.connect_ex((str(address), 9))


@given(NON_LOOPBACK_IPV4)
def test_no_datagram_reaches_a_non_loopback_address(address: object) -> None:
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock,
        pytest.raises(NetworkBlockedError),
    ):
        sock.sendto(b"x", (str(address), 9))
