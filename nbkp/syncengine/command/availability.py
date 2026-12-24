"""Whether what a command sync talks to answers: running its ``available-when``."""

from nbkp.config import CommandSyncConfig, Config
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors
from nbkp.syncengine.command.command import fill_placeholders, host_volume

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


def is_available(
    sync: CommandSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """
    Run the ``available-when`` of *sync* on its host, and return whether it succeeded.

    A sync without one is available. A check that takes too long, or whose host drops
    meanwhile, is no answer either.
    """
    if not sync.available_when:
        return True
    check = fill_placeholders(sync.available_when, sync, config)
    try:
        result = run(
            bounded_command(check),
            host_volume(sync, config),
            resolved_endpoints,
            idempotent=True,
        )
    except ssh_connection_errors():
        return False
    return result.returncode == 0
