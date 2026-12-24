"""
Running an engine's command on this machine.

Streams its output to a callback as it runs, for live progress.
"""

import codecs
import io
import locale
import os
import subprocess
from collections.abc import Callable, Iterator

type ProcessRunner = Callable[
    [list[str], Callable[[str], None] | None],
    subprocess.CompletedProcess[str],
]
"""Runs a command on the orchestrator, forwarding its output to the callback
when one is given."""


def run_local_process(
    cmd: list[str],
    on_output: Callable[[str], None] | None = None,
) -> subprocess.CompletedProcess[str]:
    """
    Run *cmd*, forwarding its merged stdout/stderr to *on_output* when given.

    Captured or forwarded, the output is read the same way (see :func:`run_streaming`),
    so the result keeps only its tail either way: without a callback (JSON output, or
    no progress) rsync's output is just as long when ``extra-options`` or the progress
    mode make it verbose.
    """
    return run_streaming(cmd, on_output or _discard)


def _discard(_chunk: str) -> None:
    pass


# os.read returns as soon as any output is available, so progress updates still
# show up immediately; the size only caps how much one forward call handles.
# Reading one character per call cost a flushing echo per character: 10 MB of
# --progress output took ~40 s to forward, while rsync stalled on the full pipe.
_STREAM_CHUNK_SIZE = 64 * 1024


# Only the end of the output is kept for the result: with --progress over
# millions of files the whole of it runs to hundreds of MB per sync, all held
# until the run ends. rsync's error, when it fails, comes
# last, so the tail is the part a failure report needs.
_STREAM_TAIL_SIZE = 64 * 1024


def run_streaming(
    cmd: list[str],
    on_output: Callable[[str], None],
    *,
    chunk_size: int = _STREAM_CHUNK_SIZE,
    tail_size: int = _STREAM_TAIL_SIZE,
) -> subprocess.CompletedProcess[str]:
    """
    Run *cmd*, forwarding its merged stdout/stderr to *on_output*.

    Reads at most *chunk_size* bytes at a time. The result's ``stdout`` holds only the
    last *tail_size* characters of it.
    """
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert proc.stdout is not None  # noqa: S101 -- set by stdout=PIPE; narrows the type
    fd = proc.stdout.fileno()
    raw_chunks = iter(lambda: os.read(fd, chunk_size), b"")
    tail = _OutputTail(tail_size)
    try:
        for chunk in _decoded(raw_chunks):
            _forward(chunk, on_output)
            tail.append(chunk)
    except BaseException:
        # Forwarding failed (a closed pipe on our stdout, Ctrl-C): stop rsync
        # before the caller reacts, or it would go on writing into a snapshot
        # directory the caller is about to remove, and keep the drive busy.
        proc.kill()
        proc.wait()
        raise
    finally:
        proc.stdout.close()
    return subprocess.CompletedProcess(cmd, proc.wait(), stdout=tail.text(), stderr="")


def _decoded(raw_chunks: Iterator[bytes]) -> Iterator[str]:
    decoder = _text_decoder()
    yield from (decoder.decode(raw) for raw in raw_chunks)
    yield decoder.decode(b"", final=True)


class _OutputTail:
    """
    The last *size* characters appended.

    Mutable so that appending stays cheap: rebuilding a bounded string on
    every chunk would copy up to *size* characters per (often tiny) progress
    update.  Chunks are joined only once they hold twice *size*, which keeps
    the cost linear in the output and the memory under ``2 * size``.
    """

    def __init__(self, size: int) -> None:
        self._size = size
        self._chunks: list[str] = []
        self._length = 0

    def append(self, chunk: str) -> None:
        self._chunks.append(chunk)
        self._length += len(chunk)
        if self._length > 2 * self._size:
            self._chunks = [self.text()]
            self._length = len(self._chunks[0])

    def text(self) -> str:
        return "".join(self._chunks)[-self._size :]


def _text_decoder() -> io.IncrementalNewlineDecoder:
    r"""
    Decode bytes as a ``text=True, errors="replace"`` pipe would.

    Same encoding as ``io.TextIOWrapper``'s default, and the same
    universal-newline translation (``\r\n`` and ``\r`` become ``\n``),
    including a multi-byte character or a ``\r\n`` split across two reads.
    Undecodable bytes become U+FFFD: rsync prints file names as they are on
    disk, which need not be in the locale's encoding, and the output is only
    displayed and kept for the result, so a strict decoder would abort the
    whole run over a name it only had to show.
    """
    encoding = locale.getpreferredencoding(do_setlocale=False)
    return io.IncrementalNewlineDecoder(
        codecs.getincrementaldecoder(encoding)(errors="replace"),
        translate=True,
    )


def _forward(chunk: str, on_output: Callable[[str], None]) -> None:
    if chunk:
        on_output(chunk)
