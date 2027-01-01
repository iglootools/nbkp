"""
Running an engine's command, and stopping it when the run is interrupted.

The command starts on this machine, and may be an ``ssh`` that runs another on a
volume's host. Its output is streamed to a callback as it runs, for live progress.
"""

import codecs
import io
import locale
import os
import subprocess
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from enum import StrEnum, auto
from types import MappingProxyType
from typing import Protocol

from pydantic import SecretStr

from nbkp.config import PASSPHRASE_ENV_PREFIX
from nbkp.remote.ssh import shell_join
from nbkp.syncengine.masking import SecretMask


class StopMethod(StrEnum):
    """How a command is told to stop when the run is interrupted."""

    SIGNAL = auto()
    """``SIGTERM``, for a command that does its work on this machine."""
    END_OF_INPUT = auto()
    """Closing its standard input, for an ``ssh`` that runs
    :func:`stoppable_remote_command`."""


type Secrets = Mapping[str, SecretStr]
"""Environment variables to give a command, whose values nobody else may see."""

NO_SECRETS: Secrets = MappingProxyType({})

type SentFiles = Mapping[str, str]
"""Files to give a command on a remote host: what each holds, by the environment
variable that gets its path there."""

NO_FILES: SentFiles = MappingProxyType({})


class ProcessRunner(Protocol):
    """
    Runs a command on the orchestrator.

    Its output goes to *on_output* when given. *stop* is how to stop the command,
    *secrets* are the environment variables only it gets, and *files* what a command on
    a remote host gets a copy of.
    """

    def __call__(
        self,
        cmd: list[str],
        on_output: Callable[[str], None] | None,
        *,
        stop: StopMethod,
        secrets: Secrets = NO_SECRETS,
        files: SentFiles = NO_FILES,
    ) -> subprocess.CompletedProcess[str]:
        """Run *cmd* and return its result."""


# What standard input starts with: "=" and a variable for each secret, or "@" and a
# variable for each file, then "+" and each line of its value. An empty line ends them.
# `read`, `case`, `printf` and `export` are built in every shell, so no value is ever on
# a command line. The copies go when the shell ends, which is once the command has.
_READ_INPUTS_SCRIPT = (
    'nbkp_nl=$(printf "\\nx"); nbkp_nl=${nbkp_nl%x}; nbkp_dir=""; '
    'while IFS= read -r nbkp_line <&3 && [ -n "$nbkp_line" ]; do '
    'case "$nbkp_line" in '
    '=*) nbkp_name="${nbkp_line#=}"; nbkp_file=""; nbkp_value=""; nbkp_sep="";; '
    '@*) nbkp_name="${nbkp_line#@}"; nbkp_sep=""; '
    'if [ -z "$nbkp_dir" ]; then nbkp_dir=$(mktemp -d) || exit 1; '
    "trap 'rm -rf \"$nbkp_dir\"' EXIT; fi; "
    'nbkp_file="$nbkp_dir/$nbkp_name"; export "$nbkp_name=$nbkp_file";; '
    '*) if [ -n "$nbkp_file" ]; then '
    'printf "%s%s" "$nbkp_sep" "${nbkp_line#+}" >>"$nbkp_file" || exit 1; '
    'else nbkp_value="$nbkp_value$nbkp_sep${nbkp_line#+}"; '
    'export "$nbkp_name=$nbkp_value"; fi; nbkp_sep="$nbkp_nl";; '
    "esac; done; "
)


def inputs_text(secrets: Secrets, files: SentFiles = NO_FILES) -> str:
    """Return the standard input that gives a command *secrets* and *files*."""
    values = [
        *((f"={name}", value.get_secret_value()) for name, value in secrets.items()),
        *((f"@{name}", content) for name, content in files.items()),
    ]
    lines = [
        line
        for header, value in values
        for line in (header, *(f"+{part}" for part in value.split("\n")))
    ]
    return "".join(f"{line}\n" for line in [*lines, ""])


def command_with_inputs(cmd: list[str]) -> list[str]:
    """
    Return the argument list that runs *cmd* with what :func:`inputs_text` gives it.

    For a short command: nothing stops it when the run is interrupted. The command
    itself reads nothing.
    """
    script = f'exec 3<&0; {_READ_INPUTS_SCRIPT}"$@" </dev/null 3<&-; exit "$?"'
    return ["sh", "-c", script, "sh", *cmd]


# On one line: csh, when it is the host's login shell, refuses a newline inside quotes.
# The watcher must not hold stdout, or ssh would wait for it once the command ended.
_STOP_AT_END_OF_INPUT_SCRIPT = (
    f"exec 3<&0; {_READ_INPUTS_SCRIPT}"
    '"$@" </dev/null 3<&- & command=$!; '
    "{ while read -r _ <&3; do :; done; "
    'kill -TERM "$command"; } >/dev/null 2>&1 & watcher=$!; '
    'exec 3<&-; wait "$command"; code=$?; '
    'kill "$watcher" 2>/dev/null; exit "$code"'
)


def stoppable_remote_command(cmd: list[str]) -> str:
    """
    Return the shell command that runs *cmd* on a host until standard input ends.

    Ending ``ssh`` does not end the command it started: sshd only closes the command's
    pipes, which one that prints nothing never notices. It would go on writing after the
    run is over, and keep the drive busy. The input ends when nbkp closes it, and also
    when nbkp is killed or the connection drops. The command itself reads nothing.

    Standard input starts with the command's secrets and files, or an empty line without
    any (:func:`run_streaming` sends them). The copies of the files are deleted once the
    command has ended, however it did.
    """
    return shell_join(["sh", "-c", _STOP_AT_END_OF_INPUT_SCRIPT, "sh", *cmd])


def run_local_process(
    cmd: list[str],
    on_output: Callable[[str], None] | None = None,
    *,
    stop: StopMethod = StopMethod.SIGNAL,
    secrets: Secrets = NO_SECRETS,
    files: SentFiles = NO_FILES,
) -> subprocess.CompletedProcess[str]:
    """
    Run *cmd*, forwarding its merged stdout/stderr to *on_output* when given.

    Captured or forwarded, the output is read the same way (see :func:`run_streaming`),
    so the result keeps only its tail either way: without a callback (JSON output, or
    no progress) rsync's output is just as long when ``extra-options`` or the progress
    mode make it verbose.
    """
    return run_streaming(
        cmd,
        on_output or _discard,
        stop=stop,
        secrets=secrets,
        files=files,
    )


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

# How long a command gets to stop before it is killed. rsync takes under a second.
_STOP_GRACE_SECONDS = 10.0


def run_streaming(
    cmd: list[str],
    on_output: Callable[[str], None],
    *,
    stop: StopMethod = StopMethod.SIGNAL,
    secrets: Secrets = NO_SECRETS,
    files: SentFiles = NO_FILES,
    chunk_size: int = _STREAM_CHUNK_SIZE,
    tail_size: int = _STREAM_TAIL_SIZE,
    stop_grace_seconds: float = _STOP_GRACE_SECONDS,
) -> subprocess.CompletedProcess[str]:
    """
    Run *cmd*, forwarding its merged stdout/stderr to *on_output*.

    Reads at most *chunk_size* bytes at a time. The result's ``stdout`` holds only the
    last *tail_size* characters of it.

    *secrets* reach *cmd* through its environment, or through its standard input when
    that is how it stops: it is then an ``ssh`` that runs
    :func:`stoppable_remote_command`. They are masked in the output. Only the second way
    can carry *files*.

    When *on_output* raises or the run is interrupted, *cmd* is stopped as *stop* says
    before the exception propagates, and killed after *stop_grace_seconds*.
    """
    by_input = stop is StopMethod.END_OF_INPUT
    # Leaving the block closes the pipes and waits for the command.
    with subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if by_input else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        # In a group of its own, ssh does not get the terminal's Ctrl-C: it has to
        # outlive it to report that the remote command stopped.
        process_group=0 if by_input else None,
        env=child_environment(NO_SECRETS if by_input else secrets),
    ) as proc:
        assert proc.stdout is not None  # noqa: S101 -- set by stdout=PIPE; narrows the type
        fd = proc.stdout.fileno()
        raw_chunks = iter(lambda: os.read(fd, chunk_size), b"")
        tail = _OutputTail(tail_size)
        try:
            if proc.stdin is not None:
                _send(proc.stdin.fileno(), inputs_text(secrets, files).encode())
            for chunk in _masked(_decoded(raw_chunks), secrets):
                _forward(chunk, on_output)
                tail.append(chunk)
        except BaseException:
            # Forwarding failed (a closed pipe on our stdout, Ctrl-C): stop the command
            # before the caller reacts, or it would go on writing into a snapshot
            # directory the caller is about to remove, and keep the drive busy.
            _stop(proc, stop, stop_grace_seconds)
            raise
    return subprocess.CompletedProcess(
        cmd,
        proc.returncode,
        stdout=tail.text(),
        stderr="",
    )


def _stop(
    proc: subprocess.Popen[bytes],
    stop: StopMethod,
    grace_seconds: float,
) -> None:
    """
    Stop *proc* and wait until it has, killing it after *grace_seconds*.

    It is not killed at once because rsync works in several processes: killing the one
    nbkp started leaves another receiving files, while ``SIGTERM`` makes it stop them.
    """
    try:
        if stop is StopMethod.SIGNAL:
            proc.terminate()
        # Closes stdin, then reads the output to its end: that comes only once every
        # process holding it has exited, rsync's children included.
        proc.communicate(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        pass
    finally:
        # Also on a second Ctrl-C during the wait.
        proc.kill()
        proc.wait()


def child_environment(
    secrets: Secrets,
    environ: Mapping[str, str] = os.environ,
) -> dict[str, str]:
    """
    Return the environment of an engine's command: *environ* with *secrets* added.

    The variables the ``env`` credential provider reads are left out: they hold every
    secret nbkp may need, and a command is only given its own.
    """
    return {
        **{
            name: value
            for name, value in environ.items()
            if not name.startswith(PASSPHRASE_ENV_PREFIX)
        },
        **{name: value.get_secret_value() for name, value in secrets.items()},
    }


def _send(fd: int, data: bytes) -> None:
    """Write *data* to *fd*, unless the command ended without reading it."""
    # Its exit code and output say why it did, so that is what gets reported.
    with suppress(BrokenPipeError):
        while data:
            data = data[os.write(fd, data) :]


def _masked(chunks: Iterator[str], secrets: Secrets) -> Iterator[str]:
    mask = SecretMask(value.get_secret_value() for value in secrets.values())
    yield from (mask.feed(chunk) for chunk in chunks)
    yield mask.flush()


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
