"""The text for the errors every command can meet, other than the config's own."""

from collections.abc import Collection, Sequence

from nbkp.lockfile import LockFileError, LockFileErrorKind
from nbkp.runlock import RunLockError, RunLockErrorKind


def format_unknown_names(
    kind: str,
    unknown: Sequence[str],
    known: Collection[str],
) -> str:
    """Return the error for option values that name no *kind* the config defines."""
    return (
        f"unknown {kind} name(s): {', '.join(unknown)}."
        f" Known {kind}s: {', '.join(sorted(known)) or '(none)'}"
    )


NO_IN_PLACE_SNAPSHOTS = (
    "the config asks for no in-place snapshots. Add `in-place-snapshots` to a volume"
    " or a sync endpoint: `nbkp preflight check` says which ones support it, and how."
)
"""The error of a command that has no folder to take a snapshot of."""


def format_run_lock_error(e: RunLockError, *, only_mounting: bool) -> str:
    """
    Return why the run lock could not be taken, and what to do.

    *only_mounting* says the command needs the lock only to mount, so ``--no-mount``
    lets it run alongside the other command.
    """
    match e.kind:
        case RunLockErrorKind.RUN_IN_PROGRESS:
            alongside = (
                " Or run it with --no-mount, which leaves the drives as they are"
                " and runs alongside the other command."
                if only_mounting
                else ""
            )
            return (
                "another nbkp command (a run, a mount, a prune, …) is in"
                f" progress (it holds {e.path}). Wait for it to finish,"
                f" then try again.{alongside}"
            )
        case RunLockErrorKind.RUN_LOCK_UNAVAILABLE:
            return (
                f"cannot take the run lock {e.path}: {e.detail}."
                " Make its directory writable, or point XDG_STATE_HOME"
                " at a writable directory."
            )


def format_lock_file_error(e: LockFileError) -> str:
    """Return why the lock file cannot be used, and what to do."""
    match e.kind:
        case LockFileErrorKind.UNREADABLE:
            return f"cannot read {e.path}: {e.detail}"
        case LockFileErrorKind.INVALID:
            return (
                f"nbkp does not understand {e.path}: somebody changed it, or a newer"
                " nbkp wrote it. Restore it from a copy, or move it away and make it"
                f" again with `nbkp lock`. {e.detail}"
            )
        case LockFileErrorKind.UNWRITABLE:
            return (
                f"cannot write {e.path}, which has the ids of the drives: {e.detail}."
                " Make its directory writable, then run the command again"
            )
