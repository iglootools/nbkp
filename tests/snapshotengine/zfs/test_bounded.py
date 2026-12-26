"""Tests for nbkp.snapshotengine.zfs.bounded: giving up on a command that hangs."""

import subprocess
import time

import pytest

from nbkp.snapshotengine.zfs.bounded import bounded_args

# What a command ignoring TERM and HUP stands for: one that nothing stops, as `zfs` is
# while it waits for a drive. It ends by itself, soon after the test.
_UNSTOPPABLE = "trap '' TERM HUP; echo started; sleep 5"


def _run(script: str, *, limit: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        bounded_args(["sh", "-c", script], limit_seconds=limit),
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("code", [0, 2])
def test_a_command_that_ends_is_passed_through(code: int) -> None:
    result = _run(f"echo name; echo why >&2; exit {code}", limit=30)
    assert (result.returncode, result.stdout, result.stderr) == (
        code,
        "name\n",
        "why\n",
    )


def test_a_command_that_ends_is_not_waited_for_longer() -> None:
    start = time.monotonic()
    _run("true", limit=30)
    assert time.monotonic() - start < 10


def test_a_command_that_nothing_stops_is_left_behind() -> None:
    start = time.monotonic()
    result = _run(_UNSTOPPABLE, limit=0.5)
    assert time.monotonic() - start < 4
    assert result.returncode == 124
    assert result.stdout == "started\n"
    assert "zfs did not finish in 0.5 seconds" in result.stderr
    assert "zpool clear" in result.stderr
