"""
Start a server on the first connection, and stop it once nobody uses it.

usage: on-demand-server.py PORT IDLE_SECONDS COMMAND [ARGUMENT...]

launchd listens, and passes its socket as standard input (`inetdCompatibility`, with
`Wait`). COMMAND is a server that listens on PORT of this computer, and that knows
nothing of launchd. On Linux, systemd-socket-proxyd does the same.

It runs on the Python 3.9 of Apple's command line tools.
"""

import asyncio
import contextlib
import signal
import socket
import sys
from collections.abc import Iterator

_START_TIMEOUT_SECONDS = 60

_Connection = tuple[asyncio.StreamReader, asyncio.StreamWriter]


class _IdleTimer:
    """Sets *is_idle* once there has been no connection for a while."""

    def __init__(self, seconds: float) -> None:
        self.is_idle = asyncio.Event()
        self._seconds = seconds
        self._connections = 0
        self._timer = self._start()

    def _start(self) -> asyncio.TimerHandle:
        loop = asyncio.get_running_loop()
        return loop.call_later(self._seconds, self.is_idle.set)

    @contextlib.contextmanager
    def connection(self) -> Iterator[None]:
        self._connections += 1
        self._timer.cancel()
        try:
            yield
        finally:
            self._connections -= 1
            if self._connections == 0:
                self._timer = self._start()


async def _connect(port: int) -> _Connection:
    """Connect to the server, which may still be starting."""
    while True:
        with contextlib.suppress(ConnectionError):
            return await asyncio.open_connection("127.0.0.1", port)
        await asyncio.sleep(0.1)


async def _copy(source: asyncio.StreamReader, target: asyncio.StreamWriter) -> None:
    while data := await source.read(1 << 16):
        target.write(data)
        await target.drain()


async def _relay(client: _Connection, port: int) -> None:
    """Pass everything between *client* and the server, until either one closes."""
    server = await asyncio.wait_for(_connect(port), _START_TIMEOUT_SECONDS)
    try:
        copies = {
            asyncio.ensure_future(_copy(client[0], server[1])),
            asyncio.ensure_future(_copy(server[0], client[1])),
        }
        _, unfinished = await asyncio.wait(
            copies,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for copy in unfinished:
            copy.cancel()
        await asyncio.gather(*copies, return_exceptions=True)
    finally:
        server[1].close()


async def _is_answering(port: int) -> bool:
    try:
        _, writer = await asyncio.open_connection("127.0.0.1", port)
    except ConnectionError:
        return False
    writer.close()
    return True


async def _run(port: int, idle_seconds: float, command: list[str]) -> None:
    timer = _IdleTimer(idle_seconds)

    async def serve(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        with timer.connection():
            try:
                await _relay((reader, writer), port)
            # Two different errors until Python 3.11.
            except (OSError, asyncio.TimeoutError) as error:  # noqa: UP041
                sys.stderr.write(f"A connection was dropped: {error!r}\n")
            finally:
                writer.close()

    # One started by hand is not to be stopped from here.
    process = (
        None
        if await _is_answering(port)
        else await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
        )
    )
    ends = {
        asyncio.ensure_future(timer.is_idle.wait()),
        *([asyncio.ensure_future(process.wait())] if process is not None else []),
    }
    try:
        listener = await asyncio.start_server(serve, sock=socket.socket(fileno=0))
        await asyncio.wait(ends, return_when=asyncio.FIRST_COMPLETED)
        # A connection that comes from now on waits for launchd to start this again.
        listener.close()
    finally:
        if process is not None and process.returncode is None:
            process.terminate()
            await process.wait()


async def _main() -> None:
    run = asyncio.ensure_future(
        _run(int(sys.argv[1]), float(sys.argv[2]), sys.argv[3:]),
    )
    # launchd stops this program alone, not the server it started.
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, run.cancel)
    with contextlib.suppress(asyncio.CancelledError):
        await run


if __name__ == "__main__":
    asyncio.run(_main())
