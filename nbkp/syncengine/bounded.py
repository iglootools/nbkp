"""Asking a question by running a command, without waiting for ever for the answer."""

from nbkp.config import Volume
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors

_TIMEOUT_SECONDS = 30
_KILL_AFTER_SECONDS = 5

# Not `timeout`, which macOS does not ship. The output is dropped so that a process the
# check leaves behind cannot keep nbkp waiting for the end of it. On one line, as
# csh, when it is the host's login shell, refuses a newline inside quotes.
_BOUNDED_SCRIPT = (
    'limit=$1; grace=$2; shift 2; "$@" </dev/null >/dev/null 2>&1 & check=$!; '
    '{ sleep "$limit"; kill -TERM "$check"; sleep "$grace"; kill -KILL "$check"; } '
    "</dev/null >/dev/null 2>&1 & watcher=$!; "
    'wait "$check"; code=$?; kill "$watcher" 2>/dev/null; exit "$code"'
)


def bounded_command(
    cmd: list[str],
    *,
    timeout_seconds: float = _TIMEOUT_SECONDS,
    kill_after_seconds: float = _KILL_AFTER_SECONDS,
) -> list[str]:
    """
    Return the argument list that runs *cmd*, silently, for a limited time.

    It exits as *cmd* does, or non-zero once *timeout_seconds* are over: *cmd* is then
    told to stop, and killed if it has not after *kill_after_seconds*.
    """
    return [
        *("sh", "-c", _BOUNDED_SCRIPT, "sh"),
        *(str(timeout_seconds), str(kill_after_seconds)),
        *cmd,
    ]


def succeeds_in_time(
    check: list[str],
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """
    Return whether *check* succeeds on the host of *volume*.

    One that takes too long, or whose host drops meanwhile, does not.
    """
    try:
        result = run(
            bounded_command(check),
            volume,
            resolved_endpoints,
            idempotent=True,
        )
    except ssh_connection_errors():
        return False
    return result.returncode == 0
