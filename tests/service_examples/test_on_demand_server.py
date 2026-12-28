"""Tests for the program that lets launchd start MEGAcmd on demand."""

import http.client
import signal
import socket
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

_PROGRAM = (
    Path(__file__).parents[2]
    / "docs/service-examples/megacmd/macos/on-demand/on-demand-server.py"
)


def _port_of(listening: socket.socket) -> int:
    port = listening.getsockname()[1]
    assert isinstance(port, int)
    return port


def _free_port() -> int:
    with closing(socket.create_server(("127.0.0.1", 0))) as found:
        return _port_of(found)


@pytest.fixture
def listener() -> Iterator[socket.socket]:
    """Return the socket that launchd would listen on."""
    with closing(socket.create_server(("127.0.0.1", 0))) as listening:
        yield listening


def _start(
    listener: socket.socket,
    port: int,
    directory: Path,
    *,
    idle_seconds: float,
) -> subprocess.Popen[bytes]:
    server = [sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1"]
    return subprocess.Popen(
        [sys.executable, str(_PROGRAM), str(port), str(idle_seconds), *server],
        stdin=listener.fileno(),
        stderr=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        cwd=directory,
    )


def _get(port: int, path: str) -> bytes:
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=20)) as client:
        client.request("GET", path)
        return client.getresponse().read()


def _answers(port: int) -> bool:
    with closing(socket.socket()) as client:
        return client.connect_ex(("127.0.0.1", port)) == 0


def test_the_server_starts_with_a_connection_and_stops_once_idle(
    tmp_path: Path,
    listener: socket.socket,
) -> None:
    (tmp_path / "photo").write_bytes(content := b"x" * 1_000_000)
    port = _free_port()

    with _start(listener, port, tmp_path, idle_seconds=0.5) as program:
        assert _get(_port_of(listener), "/photo") == content
        assert program.wait(timeout=20) == 0

    assert not _answers(port)


def test_the_server_stops_with_the_program(
    tmp_path: Path,
    listener: socket.socket,
) -> None:
    (tmp_path / "photo").write_bytes(b"x")
    port = _free_port()

    with _start(listener, port, tmp_path, idle_seconds=60) as program:
        _get(_port_of(listener), "/photo")
        program.send_signal(signal.SIGTERM)
        assert program.wait(timeout=20) == 0

    assert not _answers(port)
