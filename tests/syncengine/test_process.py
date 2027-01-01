"""Tests for nbkp.syncengine.process: running an engine's command on this machine."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.syncengine.process import (
    StopMethod,
    child_environment,
    command_with_inputs,
    inputs_text,
    run_local_process,
    run_streaming,
    stoppable_remote_command,
)


class TestRunLocalProcess:
    def test_captures_stdout_and_stderr_merged(self) -> None:
        result = run_local_process(_emit_cmd(b"out\r\n", stderr=b"err\n", exit_code=23))
        assert result.returncode == 23
        assert result.stdout == "out\nerr\n"
        assert result.stderr == ""

    def test_keeps_only_the_tail_of_captured_output(self) -> None:
        """
        Regression: captured output was kept whole.

        Without a callback (JSON output) rsync ran through ``subprocess.run`` and its
        output, hundreds of MB with ``--progress per-file``, stayed in memory.
        """
        tail_size = 64 * 1024
        code = f"import sys; sys.stdout.write('x' * {tail_size * 4} + 'end')"

        result = run_local_process([sys.executable, "-c", code])

        assert len(result.stdout) == tail_size
        assert result.stdout.endswith("end")

    def test_replaces_undecodable_bytes(self) -> None:
        """Regression: a name not in the locale's encoding aborted the run."""
        result = run_local_process(_emit_cmd(b"caf\xe9\n", stderr=b"\xff\n"))
        assert result.stdout == "caf\ufffd\n\ufffd\n"

    def test_streams_output_to_the_callback(self) -> None:
        chunks: list[str] = []

        result = run_local_process(
            _emit_cmd(b"sending incremental file list\r\nfile.txt\n"),
            chunks.append,
        )

        assert result.returncode == 0
        assert result.stdout == "sending incremental file list\nfile.txt\n"
        assert "".join(chunks) == result.stdout


def _emit_cmd(data: bytes, *, stderr: bytes = b"", exit_code: int = 0) -> list[str]:
    """Return a command writing *data* and *stderr* to stdout and stderr, unbuffered."""
    code = (
        "import sys\n"
        f"sys.stdout.buffer.write({data!r}); sys.stdout.flush()\n"
        f"sys.stderr.buffer.write({stderr!r}); sys.stderr.flush()\n"
        f"sys.exit({exit_code})\n"
    )
    return [sys.executable, "-c", code]


class TestRunStreaming:
    """Chunked reads decode exactly like the ``text=True`` pipe they replaced."""

    def test_translates_newlines_like_a_text_pipe(self) -> None:
        result = run_streaming(_emit_cmd(b"a\r\nb\rc\n"), lambda _: None)
        assert result.stdout == "a\nb\nc\n"

    def test_decodes_characters_and_crlf_split_across_reads(self) -> None:
        chunks: list[str] = []
        result = run_streaming(
            _emit_cmd("é\r\n€".encode()),
            chunks.append,
            chunk_size=1,
        )
        assert result.stdout == "é\n€"
        # One byte per read: the halves of "é" and of "\r\n" are joined.
        assert chunks == ["é", "\n", "€"]
        assert "" not in chunks

    def test_replaces_undecodable_bytes(self) -> None:
        """Regression: a name not in the locale's encoding aborted the run."""
        chunks: list[str] = []
        result = run_streaming(_emit_cmd(b"caf\xe9\n"), chunks.append)
        assert result.stdout == "caf\ufffd\n"
        assert "".join(chunks) == result.stdout

    def test_merges_stderr_and_keeps_exit_code(self) -> None:
        result = run_streaming(
            _emit_cmd(b"out\n", stderr=b"err\n", exit_code=23),
            lambda _: None,
        )
        assert result.returncode == 23
        assert result.stdout == "out\nerr\n"
        assert result.stderr == ""

    def test_kills_the_child_when_forwarding_raises(self) -> None:
        """
        Regression: a failing forward left rsync running.

        `nbkp run -p overall | head` left rsync running once echoing its output raised
        BrokenPipeError.
        """
        code = "import os, time\nprint(os.getpid(), flush=True)\ntime.sleep(60)\n"
        pids: list[int] = []

        def on_output(chunk: str) -> None:
            pids.append(int(chunk))
            raise BrokenPipeError

        with pytest.raises(BrokenPipeError):
            run_streaming([sys.executable, "-c", code], on_output)

        # Killed and reaped: the pid no longer exists.
        with pytest.raises(ProcessLookupError):
            os.kill(pids[0], 0)

    def test_lets_the_command_stop_its_own_processes(self, tmp_path: Path) -> None:
        """
        Regression: rsync was killed outright, which left its receiver writing.

        rsync receives files in a second process, which it stops when it gets SIGTERM.
        """
        stopped = tmp_path / "stopped"
        script = (
            'trap "touch $0; exit 20" TERM; echo ready; while :; do sleep 0.05; done'
        )

        with pytest.raises(BrokenPipeError):
            run_streaming(["sh", "-c", script, str(stopped)], _raise_broken_pipe)

        assert stopped.exists()

    def test_kills_a_command_that_does_not_stop(self) -> None:
        script = 'trap "" TERM; echo ready; while :; do sleep 0.05; done'
        start = time.monotonic()

        with pytest.raises(BrokenPipeError):
            run_streaming(
                ["sh", "-c", script],
                _raise_broken_pipe,
                stop_grace_seconds=0.2,
            )

        assert time.monotonic() - start < 5


def _raise_broken_pipe(_chunk: str) -> None:
    raise BrokenPipeError


class TestStoppableRemoteCommand:
    """The wrapper runs in a local ``sh`` here, as the host's shell would run it."""

    def test_keeps_the_output_and_exit_code(self) -> None:
        cmd = _emit_cmd(b"it's $HOME\n", stderr=b"err\n", exit_code=23)

        result = run_local_process(
            ["sh", "-c", stoppable_remote_command(cmd)],
            stop=StopMethod.END_OF_INPUT,
        )

        assert (result.returncode, result.stdout) == (23, "it's $HOME\nerr\n")

    def test_stops_the_command_when_the_run_is_interrupted(self) -> None:
        code = "import os, time\nprint(os.getpid(), flush=True)\ntime.sleep(60)\n"
        pids: list[int] = []

        def on_output(chunk: str) -> None:
            pids.append(int(chunk))
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            run_streaming(
                ["sh", "-c", stoppable_remote_command([sys.executable, "-c", code])],
                on_output,
                stop=StopMethod.END_OF_INPUT,
            )

        with pytest.raises(ProcessLookupError):
            os.kill(pids[0], 0)

    def test_the_command_has_no_input(self) -> None:
        result = run_local_process(
            ["sh", "-c", stoppable_remote_command(["cat"])],
            stop=StopMethod.END_OF_INPUT,
        )
        assert (result.returncode, result.stdout) == (0, "")

    def test_forwards_large_output_in_few_chunks(self) -> None:
        size = 1_000_000
        # The child builds the payload: Linux caps one argument at 128 KiB.
        cmd = [sys.executable, "-c", f"import sys; sys.stdout.write('x' * {size})"]
        chunks: list[str] = []
        run_streaming(cmd, chunks.append)
        assert "".join(chunks) == "x" * size
        assert len(chunks) < 1_000

    def test_keeps_only_the_tail_of_the_output(self) -> None:
        """
        Keep only the tail of the output, where rsync's error lands.

        The output was already forwarded.
        """
        code = "import sys\nfor i in range(10_000): sys.stdout.write(f'{i}\\n')\n"
        chunks: list[str] = []

        result = run_streaming(
            [sys.executable, "-c", code],
            chunks.append,
            chunk_size=7,
            tail_size=20,
        )

        forwarded = "".join(chunks)
        assert forwarded == "".join(f"{i}\n" for i in range(10_000))
        assert result.stdout == forwarded[-20:]


class TestSecrets:
    """Both ways a command gets them: its environment, and the input of an ``ssh``."""

    @staticmethod
    def _run(
        cmd: list[str],
        stop: StopMethod,
        secrets: dict[str, str],
    ) -> tuple[int, str]:
        result = run_local_process(
            cmd
            if stop is StopMethod.SIGNAL
            else ["sh", "-c", stoppable_remote_command(cmd)],
            stop=stop,
            secrets={name: SecretStr(value) for name, value in secrets.items()},
        )
        return result.returncode, result.stdout

    @pytest.mark.parametrize("stop", StopMethod)
    @pytest.mark.parametrize(
        "value",
        [
            "plain",
            " it's $HOME `id` \\n %s \" * ",
            "+=two\n\nlines\n",
            "é" * 5_000,
        ],
    )
    def test_the_command_gets_the_exact_value(
        self,
        stop: StopMethod,
        value: str,
        tmp_path: Path,
    ) -> None:
        # Compared in a file: the output would be masked.
        got = tmp_path / "got"
        code = (
            "import os, pathlib, sys;"
            "got = '|'.join(os.environ[name] for name in 'AB');"
            "pathlib.Path(sys.argv[1]).write_text(got, encoding='utf-8')"
        )

        self._run(
            [sys.executable, "-c", code, str(got)],
            stop,
            {"A": value, "B": "other"},
        )

        assert got.read_text(encoding="utf-8") == f"{value}|other"

    @pytest.mark.parametrize("stop", StopMethod)
    def test_a_printed_secret_is_masked(self, stop: StopMethod) -> None:
        cmd = ["sh", "-c", 'echo "login with $TOKEN"; exit 3']
        assert self._run(cmd, stop, {"TOKEN": "s3cret"}) == (3, "login with ***\n")

    @pytest.mark.parametrize("stop", StopMethod)
    def test_the_secret_is_on_no_command_line(self, stop: StopMethod) -> None:
        """One on the command's or its wrapper's would show, masked, in the output."""
        listing = ["sh", "-c", "ps -o args= -p $$ -p $PPID; true"]
        _, output = self._run(listing, stop, {"TOKEN": "s3cret"})
        assert "ps -o args=" in output
        assert "***" not in output

    def test_the_other_credentials_are_kept_from_the_command(self) -> None:
        """The ``env`` provider reads every secret from nbkp's own environment."""
        environ = {"NBKP_PASSPHRASE_DISK1": "disk", "HOME": "/home/me"}
        assert child_environment({"TOKEN": SecretStr("s3cret")}, environ) == {
            "HOME": "/home/me",
            "TOKEN": "s3cret",
        }

    def test_a_command_that_ends_at_once_reports_its_own_error(self) -> None:
        """An ``ssh`` that cannot connect never reads the secrets."""
        result = run_local_process(
            ["sh", "-c", "exec <&-; echo refused; exit 255"],
            stop=StopMethod.END_OF_INPUT,
            secrets={"TOKEN": SecretStr("x" * 200_000)},
        )
        assert (result.returncode, result.stdout) == (255, "refused\n")


class TestSentFiles:
    """What a remote command gets a copy of; ``sh`` stands for the host here."""

    @staticmethod
    def _temporary(tmp_path: Path, cmd: list[str]) -> list[str]:
        """Return *cmd* with *tmp_path* as the directory of its temporary files."""
        return ["env", f"TMPDIR={tmp_path}", *cmd]

    @pytest.mark.parametrize(
        "content",
        [
            "",
            "no newline",
            "one\n",
            "\n\n it's $HOME `id` \\n %s \" * \r\n=A\n@B\n+\n\n",
            "é" * 200_000,
        ],
        # pytest puts the id in the environment, where Linux takes no long value.
        ids=["empty", "no-newline", "one-line", "special", "large"],
    )
    def test_the_copy_is_exact_and_deleted_afterwards(
        self,
        content: str,
        tmp_path: Path,
    ) -> None:
        got, host = tmp_path / "got", tmp_path / "host"
        host.mkdir()
        script = 'cat "$CONF" "$OTHER" >"$1"; echo "$TOKEN $CONF"; exit 3'

        result = run_local_process(
            self._temporary(
                host,
                [
                    "sh",
                    "-c",
                    stoppable_remote_command(["sh", "-c", script, "sh", str(got)]),
                ],
            ),
            stop=StopMethod.END_OF_INPUT,
            secrets={"TOKEN": SecretStr("s3cret")},
            files={"CONF": content, "OTHER": "|other"},
        )

        assert result.returncode == 3
        assert result.stdout.startswith("*** ")
        assert got.read_bytes().decode() == f"{content}|other"
        assert list(host.iterdir()) == []

    def test_only_its_owner_can_reach_the_copy(self, tmp_path: Path) -> None:
        script = 'ls -ld "$(dirname "$CONF")"'
        result = run_local_process(
            self._temporary(
                tmp_path,
                ["sh", "-c", stoppable_remote_command(["sh", "-c", script])],
            ),
            stop=StopMethod.END_OF_INPUT,
            files={"CONF": "a"},
        )
        assert result.stdout.startswith("drwx------")

    def test_the_copy_is_deleted_when_the_run_is_interrupted(
        self,
        tmp_path: Path,
    ) -> None:
        seen: list[bool] = []

        def on_output(chunk: str) -> None:
            seen.append(Path(chunk.strip()).exists())
            raise KeyboardInterrupt

        script = 'echo "$CONF"; exec sleep 60'
        with pytest.raises(KeyboardInterrupt):
            run_streaming(
                self._temporary(
                    tmp_path,
                    ["sh", "-c", stoppable_remote_command(["sh", "-c", script])],
                ),
                on_output,
                stop=StopMethod.END_OF_INPUT,
                files={"CONF": "a"},
            )

        assert seen == [True]
        assert list(tmp_path.iterdir()) == []

    def test_nothing_runs_without_its_copy(self, tmp_path: Path) -> None:
        (tmp_path / "mktemp").write_text("#!/bin/sh\nexit 1\n")
        (tmp_path / "mktemp").chmod(0o755)
        result = run_local_process(
            [
                "env",
                f"PATH={tmp_path}:{os.environ['PATH']}",
                *("sh", "-c", stoppable_remote_command(["echo", "ran"])),
            ],
            stop=StopMethod.END_OF_INPUT,
            files={"CONF": "a"},
        )
        assert result.returncode != 0
        assert "ran" not in result.stdout

    def test_a_short_command_gets_the_same(self, tmp_path: Path) -> None:
        script = 'cat "$CONF"; echo "|$TOKEN"; cat; exit 3'
        result = subprocess.run(
            self._temporary(tmp_path, command_with_inputs(["sh", "-c", script])),
            input=inputs_text({"TOKEN": SecretStr("s3cret")}, {"CONF": "a\nb"}),
            capture_output=True,
            text=True,
            check=False,
        )
        assert (result.returncode, result.stdout) == (3, "a\nb|s3cret\n")
        assert list(tmp_path.iterdir()) == []
