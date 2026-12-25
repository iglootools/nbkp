"""A network between nbkp and a test server that a test can break."""

import contextlib
import socket
import threading
from collections.abc import Generator
from contextlib import contextmanager

from nbkp.config import SshEndpoint


class BreakableLink:
    """
    A TCP relay to a server, which can go silent.

    Silent is what Wi-Fi that dropped or a laptop that went to sleep looks like from the
    other side: nothing arrives any more, and nothing says that the connection is over.
    """

    def __init__(self, host: str, port: int) -> None:
        """Relay a local port of its own to *host* and *port*."""
        self._target = (host, port)
        self._up = threading.Event()
        self._up.set()
        self._sockets: list[socket.socket] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def go_silent(self) -> None:
        """Stop relaying in both directions, and leave every connection open."""
        self._up.clear()

    def close(self) -> None:
        """Close every connection."""
        for end in [self._listener, *self._sockets]:
            # Wakes the thread that reads from it, which close() alone does not.
            with contextlib.suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)
            end.close()

    def _accept(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                client, _ = self._listener.accept()
                server = socket.create_connection(self._target, timeout=10)
                # The timeout is for connecting: a connection may well stay idle longer.
                server.settimeout(None)
                self._sockets += [client, server]
                for ends in [(client, server), (server, client)]:
                    threading.Thread(target=self._relay, args=ends, daemon=True).start()

    def _relay(self, source: socket.socket, target: socket.socket) -> None:
        with contextlib.suppress(OSError):
            while data := source.recv(65536):
                if self._up.is_set():
                    target.sendall(data)
            target.shutdown(socket.SHUT_WR)


@contextmanager
def breakable_link(
    server: SshEndpoint,
) -> Generator[tuple[SshEndpoint, BreakableLink]]:
    """Provide *server* as reached through a link, and the link."""
    link = BreakableLink(server.host, server.port)
    try:
        yield server.model_copy(update={"port": link.port}), link
    finally:
        link.close()
