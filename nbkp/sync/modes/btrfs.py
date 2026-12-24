"""Btrfs snapshot sync: a read-only snapshot of ``staging/`` once rsync filled it."""

from nbkp.config import SyncConfig
from nbkp.fsprotocol import Snapshot
from nbkp.snapshotengine.btrfs.engine import create_snapshot
from nbkp.snapshotengine.common import ensure_after_latest
from nbkp.snapshotengine.errors import SnapshotOp
from nbkp.sync.modes.common import RunContext


def take_btrfs_snapshot(
    sync: SyncConfig,
    latest: Snapshot | None,
    ctx: RunContext,
) -> str:
    """
    Snapshot ``staging/`` read-only, named from the clock, and return its path.

    Raises :class:`~nbkp.snapshotengine.errors.SnapshotOperationError` when the snapshot
    would not come after *latest* (see
    :func:`~nbkp.snapshotengine.common.ensure_after_latest`), or cannot be taken.
    """
    now = ctx.clock()
    ensure_after_latest(
        sync,
        ctx.config,
        now=now,
        platform=ctx.platform,
        latest=latest,
        op=SnapshotOp.CREATE,
    )
    return create_snapshot(
        sync,
        ctx.config,
        now=now,
        platform=ctx.platform,
        resolved_endpoints=ctx.resolved_endpoints,
        run=ctx.run_command,
    )


def check_btrfs_snapshot(
    sync: SyncConfig,
    latest: Snapshot | None,
    ctx: RunContext,
) -> None:
    """
    Check that a snapshot taken now would come after *latest*; it only reads.

    A dry run checks it so that it does not report success for a run that will be
    refused. Raises :class:`~nbkp.snapshotengine.errors.SnapshotOperationError` when it
    would not.
    """
    ensure_after_latest(
        sync,
        ctx.config,
        now=ctx.clock(),
        platform=ctx.platform,
        latest=latest,
        op=SnapshotOp.CREATE,
    )
