"""Hard-link snapshot sync: rsync into a new snapshot dir with ``--link-dest``."""

from nbkp.config import SyncConfig
from nbkp.fsprotocol import Snapshot
from nbkp.snapshotengine.common import destination_volume, ensure_after_latest
from nbkp.snapshotengine.directories import cleanup_orphaned_snapshots, delete_snapshot
from nbkp.snapshotengine.errors import SnapshotOp, SnapshotOperationError
from nbkp.snapshotengine.hardlink.engine import (
    create_snapshot_dir,
    snapshot_path_for,
)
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


def make_snapshot_dir(
    sync: SyncConfig,
    latest: Snapshot | None,
    ctx: RunContext,
) -> str:
    """
    Create the new snapshot's directory, named from the clock, and return its path.

    Raises :class:`~nbkp.snapshotengine.errors.SnapshotOperationError` when the snapshot
    would not come after *latest* (see
    :func:`~nbkp.snapshotengine.common.ensure_after_latest`), or cannot be created.
    """
    now = ctx.clock()
    ensure_after_latest(
        sync,
        ctx.config,
        now=now,
        platform=ctx.platform,
        latest=latest,
        op=SnapshotOp.MKDIR,
    )
    return create_snapshot_dir(
        sync,
        ctx.config,
        now=now,
        platform=ctx.platform,
        resolved_endpoints=ctx.resolved_endpoints,
        run=ctx.run_command,
    )


def name_snapshot_dir(
    sync: SyncConfig,
    latest: Snapshot | None,
    ctx: RunContext,
) -> str:
    """
    Return the path the new snapshot's directory would have, creating nothing.

    It is checked to come after *latest*, as :func:`make_snapshot_dir` does: the check
    only reads, and a dry run must not report success for a run that will be refused.
    Raises :class:`~nbkp.snapshotengine.errors.SnapshotOperationError` when it would
    not.
    """
    now = ctx.clock()
    ensure_after_latest(
        sync,
        ctx.config,
        now=now,
        platform=ctx.platform,
        latest=latest,
        op=SnapshotOp.MKDIR,
    )
    return snapshot_path_for(sync, ctx.config, now=now, platform=ctx.platform)


def discard_snapshot_dir(
    snapshot_path: str,
    sync: SyncConfig,
    ctx: RunContext,
) -> tuple[SyncWarning, ...]:
    """
    Remove a snapshot directory a failed sync left, warning when that fails.

    A leftover is harmless: the next run's orphan cleanup removes it, or fails that
    run before ``latest`` can move past it. So a failure here is a warning.
    """
    try:
        delete_snapshot(
            snapshot_path,
            destination_volume(sync, ctx.config),
            ctx.resolved_endpoints,
            run=ctx.run_command,
        )
    except SnapshotOperationError as e:
        return (SyncWarning.snapshot_failed(SyncWarningKind.SNAPSHOT_DIR_CLEANUP, e),)
    else:
        return ()
