"""Remove the half-written snapshots of failed syncs, before a new one is taken."""

from nbkp.config import SyncConfig
from nbkp.snapshotengine.directories import cleanup_orphaned_snapshots
from nbkp.snapshotengine.errors import SnapshotOp, SnapshotOperationError
from nbkp.sync.modes.common import RunContext
from nbkp.sync.results import (
    SnapshotFailure,
    SyncFailureKind,
    SyncResult,
    SyncWarning,
    SyncWarningKind,
)


def clean_up_orphans(
    sync: SyncConfig,
    ctx: RunContext,
) -> tuple[SyncWarning, ...] | SyncResult:
    """
    Remove the snapshots left by failed syncs; a failed result when one stays.

    An orphan that cannot be deleted fails the sync before a new snapshot is made:
    the new one would move ``latest`` past the orphan, which orphan cleanup then
    never looks at again, and retention and ``snapshots show`` would count the
    incomplete tree as a backup. When orphans cannot be looked for (``latest`` absent,
    a listing that failed), nothing was deleted, and the sync goes on with a warning.
    """
    try:
        cleanup_orphaned_snapshots(
            sync,
            ctx.config,
            resolved_endpoints=ctx.resolved_endpoints,
            run=ctx.run_command,
        )
    except SnapshotOperationError as e:
        match e.op:
            case SnapshotOp.DELETE:
                return SyncResult.failed(
                    sync.slug,
                    failure=SyncFailureKind.ORPHAN_CLEANUP,
                    snapshot_failure=SnapshotFailure.from_error(e),
                )
            case _:
                return (SyncWarning.snapshot_failed(SyncWarningKind.ORPHAN_CLEANUP, e),)
    else:
        return ()
