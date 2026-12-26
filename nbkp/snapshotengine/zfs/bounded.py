"""Running a ``zfs`` command without waiting for ever for a drive that is gone."""

LIMIT_SECONDS = 600
"""
How long a ``zfs`` command may take.

Far more than one needs: a snapshot first writes what the sync left in memory, up to a
few gigabytes, which takes minutes on a slow drive.
"""

# ZFS makes a command wait for a drive that was pulled out until the drive is back, and
# nothing kills the command meanwhile, not even KILL. So the script waits for a timer,
# which the command stops when it ends, and leaves behind a command that does not. The
# command writes to files: with nbkp's own output open, it would keep nbkp, or the SSH
# connection, waiting all the same. Once the files are gone, a command that ends late
# signals nothing.
#
# The timer starts before the traps are set. Until the new process becomes `sleep`, it
# is a copy of the shell, traps included, and would lose the signal of a command that
# ends at once. nbkp would then wait until the limit, up to 4 times in 100 on a busy
# machine.
#
# On one line, as csh, when it is the host's login shell, refuses a newline inside
# quotes.
_BOUNDED_SCRIPT = (
    "limit=$1; shift; out=$(mktemp -d) || exit; "
    'sleep "$limit" </dev/null >/dev/null 2>&1 & timer=$!; '
    "trap 'rm -rf \"$out\"' EXIT; trap 'kill \"$timer\"; exit 130' INT HUP TERM; "
    '{ "$@" >"$out/stdout" 2>"$out/stderr"; echo $? >"$out/code" && kill "$timer"; } '
    "</dev/null >/dev/null 2>&1 & "
    'wait "$timer" 2>/dev/null; cat "$out/stdout"; cat "$out/stderr" >&2; '
    '[ -s "$out/code" ] && exit "$(cat "$out/code")"; '
    'echo "zfs did not finish in $limit seconds, and may still do so later. Check that'
    ' the drive is connected, then run zpool clear on its pool." >&2; exit 124'
)


def bounded_args(cmd: list[str], *, limit_seconds: float = LIMIT_SECONDS) -> list[str]:
    """
    Return the argument list that runs the ``zfs`` command *cmd* for a limited time.

    It prints what *cmd* does and exits as it does, or says so and exits with 124 once
    *limit_seconds* are over. *cmd* is then left running, and may still complete when
    the drive is back.
    """
    return ["sh", "-c", _BOUNDED_SCRIPT, "sh", str(limit_seconds), *cmd]
