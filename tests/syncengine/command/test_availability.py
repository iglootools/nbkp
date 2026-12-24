"""Tests for ``available-when``: how long it may run, and what counts as an answer."""

import subprocess
import time
from pathlib import Path

import pytest

from nbkp.config import CommandSyncConfig, Config, LocalVolume, SyncEndpoint
from nbkp.syncengine.bounded import bounded_command
from nbkp.syncengine.command.availability import is_available
from tests.fakes import FakeCommandRunner


def _run(script: str, *args: str, timeout: float = 30) -> tuple[int, float]:
    """Run *script* bounded, and return its exit code and how long it took."""
    started = time.monotonic()
    result = subprocess.run(
        bounded_command(
            ["sh", "-c", script, "sh", *args],
            timeout_seconds=timeout,
            kill_after_seconds=0.2,
        ),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.stdout == ""
    return result.returncode, time.monotonic() - started


@pytest.mark.parametrize("exit_code", [0, 3])
def test_a_check_keeps_its_exit_code_and_arguments(exit_code: int) -> None:
    code, _ = _run('echo out; test "$1" = "a  b" && exit "$2"', "a  b", str(exit_code))
    assert code == exit_code


@pytest.mark.parametrize("ignore", ["", 'trap "" TERM; '])
def test_a_check_that_hangs_is_stopped(ignore: str) -> None:
    code, seconds = _run(f"{ignore}while :; do sleep 0.05; done", timeout=0.2)
    assert code != 0
    assert seconds < 5


def test_a_process_left_behind_does_not_keep_nbkp_waiting() -> None:
    code, seconds = _run("sleep 10 & exit 0")
    assert code == 0
    assert seconds < 5


def test_a_connection_lost_is_no_answer(tmp_path: Path) -> None:
    sync = CommandSyncConfig(
        slug="s",
        source="in",
        command=["tool"],
        available_when=["probe"],
    )
    config = Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path))},
        sync_endpoints={"in": SyncEndpoint(slug="in", volume="v")},
        syncs={"s": sync},
    )
    run = FakeCommandRunner().on("sh", returns=OSError("connection reset"))

    assert not is_available(sync, config, {}, run=run)
