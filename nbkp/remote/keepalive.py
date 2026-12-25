"""Closing an SSH connection whose server stopped answering."""

import threading
from collections.abc import Generator
from contextlib import contextmanager
from typing import Protocol

_UNANSWERED_KEEPALIVES = 3
"""ssh's default ``ServerAliveCountMax``."""


class _Transport(Protocol):
    """The part of a Paramiko transport that this needs."""

    def is_active(self) -> bool: ...

    def global_request(self, kind: str) -> object: ...

    def close(self) -> None: ...


@contextmanager
def close_when_silent(
    transport: _Transport,
    interval_seconds: float,
) -> Generator[None]:
    """
    Close *transport* once its server leaves three intervals of keepalives unanswered.

    As ``ServerAliveInterval`` has ssh do. Closing it ends whatever waits on one of its
    channels. When the network drops or the server goes to sleep, nothing else would:
    nothing says that the connection is over, so a command would be waited for forever.

    Not Paramiko's ``set_keepalive``, which sends requests and asks for no answer.
    """
    stopped = threading.Event()

    def ask_until_stopped() -> None:
        while not stopped.wait(interval_seconds) and transport.is_active():
            deadline = threading.Timer(
                interval_seconds * _UNANSWERED_KEEPALIVES,
                transport.close,
            )
            deadline.daemon = True  # noqa: DC05 -- threading reads it
            deadline.start()
            # Returns once the server answers, or once the transport is closed.
            transport.global_request("keepalive@openssh.com")
            deadline.cancel()

    threading.Thread(target=ask_until_stopped, daemon=True).start()
    try:
        yield
    finally:
        stopped.set()
