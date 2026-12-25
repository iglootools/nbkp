"""Tests for nbkp.remote.keepalive: closing a connection whose server is silent."""

import threading
import time

from nbkp.remote.keepalive import close_when_silent

_INTERVAL_SECONDS = 0.02


class _Transport:
    """A Paramiko transport to a server that answers the first *answers* requests."""

    def __init__(self, answers: int) -> None:
        self._answers = answers
        self.requests = 0
        self.closed = threading.Event()

    def is_active(self) -> bool:
        return not self.closed.is_set()

    def global_request(self, kind: str) -> None:
        assert kind == "keepalive@openssh.com"
        self.requests += 1
        if self.requests > self._answers:
            self.closed.wait()

    def close(self) -> None:
        self.closed.set()


def test_a_server_that_stops_answering_is_closed() -> None:
    transport = _Transport(answers=2)

    with close_when_silent(transport, _INTERVAL_SECONDS):
        assert transport.closed.wait(timeout=10)

    assert transport.requests == 3


def test_a_server_that_answers_stays_open() -> None:
    transport = _Transport(answers=1_000_000)

    with close_when_silent(transport, _INTERVAL_SECONDS):
        time.sleep(_INTERVAL_SECONDS * 10)

    assert transport.requests > 0
    assert not transport.closed.is_set()


def test_nothing_is_asked_once_the_connection_is_released() -> None:
    transport = _Transport(answers=1_000_000)

    with close_when_silent(transport, _INTERVAL_SECONDS):
        pass
    time.sleep(_INTERVAL_SECONDS * 5)

    assert transport.requests == 0
