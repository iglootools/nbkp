"""An SSH agent with one key, which knows whether its client hung up."""

import os
import socket
import tempfile
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

_REQUEST_LENGTH = 5
"""The length of a request for the keys: four bytes of size, then its type."""

_IDENTITIES_ANSWER = b"\x0c"


def _string(value: bytes) -> bytes:
    return len(value).to_bytes(4) + value


class RecordingAgent:
    """Answers one client, then waits for it to close the connection."""

    def __init__(self, listener: socket.socket, public_key: bytes) -> None:
        self._listener = listener
        one_key = (1).to_bytes(4) + _string(public_key) + _string(b"comment")
        self._answer = _string(_IDENTITIES_ANSWER + one_key)
        self.asked = threading.Event()
        self.closed = threading.Event()

    def serve(self) -> None:
        client, _ = self._listener.accept()
        with client:
            client.recv(_REQUEST_LENGTH, socket.MSG_WAITALL)
            client.sendall(self._answer)
            self.asked.set()
            if client.recv(1) == b"":
                self.closed.set()


@contextmanager
def recording_agent(public_key: bytes) -> Generator[RecordingAgent]:
    """Make a :class:`RecordingAgent` that lists *public_key* this process's agent."""
    saved = os.environ.get("SSH_AUTH_SOCK")
    # Not tmp_path, which can exceed the length a socket's path may have.
    with (
        tempfile.TemporaryDirectory() as directory,
        socket.socket(socket.AF_UNIX) as listener,
    ):
        path = str(Path(directory) / "agent")
        listener.bind(path)
        listener.listen()
        agent = RecordingAgent(listener, public_key)
        threading.Thread(target=agent.serve, daemon=True).start()
        os.environ["SSH_AUTH_SOCK"] = path
        try:
            yield agent
        finally:
            if saved is not None:
                os.environ["SSH_AUTH_SOCK"] = saved
            else:
                del os.environ["SSH_AUTH_SOCK"]
