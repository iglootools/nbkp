"""Snapshots taken of ``staging/`` once the sync filled it, or of a source."""

from nbkp.config import SyncConfig
from nbkp.fsprotocol import Snapshot
from nbkp.snapshotengine.common import CreateSnapshotFn, ensure_after_latest
from nbkp.snapshotengine.errors import SnapshotOp
from nbkp.sync.modes.common import RunContext


def take_snapshot(
    sync: SyncConfig,
    create_snapshot: CreateSnapshotFn,
    latest: Snapshot | None,
    ctx: RunContext,
) -> str:
    """
    Snapshot what *sync* captures with *create_snapshot*, and return the path.

    The clock names it.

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


def check_snapshot(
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
