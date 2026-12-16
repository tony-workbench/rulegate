"""How a model call connects: a broken IPv6 route must not leave a call waiting for minutes."""

import socket
import time

import pytest

from rulegate import llm

REAL_SOCKET = socket.socket


@pytest.fixture
def listener():
    with REAL_SOCKET() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        yield server.getsockname()[1]


@pytest.fixture
def two_addresses(monkeypatch, listener):
    """The host has an IPv6 address whose route hangs and an IPv4 address that answers."""
    monkeypatch.setattr(llm, "_worked", {})
    monkeypatch.setattr(llm.socket, "getaddrinfo", lambda host, port, *a: [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2001:db8::1", port, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
    ])
    waits = []

    class Hanging:
        def __init__(self, *args):
            self.wait = None

        def settimeout(self, seconds):
            self.wait = seconds

        def connect(self, address):
            waits.append(self.wait)
            raise TimeoutError("timed out")

        def close(self):
            pass

    monkeypatch.setattr(llm.socket, "socket", lambda family, *a: Hanging() if family == socket.AF_INET6 else REAL_SOCKET(family, *a))
    return listener, waits


def test_ipv4_is_tried_first_and_remembered(two_addresses):
    port, waits = two_addresses
    with llm._connect(("api.example", port), 300) as sock:
        assert sock.family == socket.AF_INET and sock.gettimeout() == 300
    assert waits == [] and llm.connected_over("api.example") == "IPv4"


def test_a_hanging_ipv6_connect_gives_up_after_the_connect_wait_and_ipv4_is_used(two_addresses):
    port, waits = two_addresses
    llm._worked["api.example"] = socket.AF_INET6
    with llm._connect(("api.example", port), 300) as sock:
        assert sock.family == socket.AF_INET
    assert waits == [llm.CONNECT_WAIT] and llm.connected_over("api.example") == "IPv4"


def test_no_address_answering_is_a_clear_model_unavailable(monkeypatch):
    monkeypatch.setattr(llm, "CONNECT_WAIT", 0.2)
    with REAL_SOCKET() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed again, so nothing listens
    monkeypatch.setattr(llm.socket, "getaddrinfo", lambda host, port, *a: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))])
    start = time.monotonic()
    with pytest.raises(OSError, match="no address of api.example accepted a connection within 0.2 seconds; tried IPv4"):
        llm._connect(("api.example", port), 300)
    assert time.monotonic() - start < 2


def test_https_model_calls_connect_this_way():
    handlers = [h for h in llm._opener.handlers if isinstance(h, llm._Handler)]
    assert handlers and llm._Connection("api.example")._create_connection is llm._connect
