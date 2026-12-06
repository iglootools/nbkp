"""
The plan of a sync: the commands a run would execute for it, decided up front.

:func:`plan_sync` is a decider: from a sync's preflight status and the config it
returns the steps the run takes, each with its command line, without running
anything. ``run --dry-run`` shows these plans, so the preview comes from the same
command builders the run uses and cannot drift from them. The snapshot name the
clock gives at run time is the placeholder :data:`PLANNED_SNAPSHOT_NAME`.
"""

from dataclasses import dataclass
from enum import StrEnum

from nbkp.config import Config, SnapshotMode
from nbkp.fsprotocol import LATEST_LINK, SNAPSHOTS_DIR, STAGING_DIR
from nbkp.preflight import SyncStatus
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.snapshots.btrfs import build_create_snapshot_args
from nbkp.snapshots.common import build_update_latest_args, resolve_dest_path
from nbkp.snapshots.hardlinks import build_mkdir_snapshot_args
from nbkp.sync.rsync import (
    build_rsync_command,
    hard_link_dest_suffix,
    hard_link_link_dest,
)

PLANNED_SNAPSHOT_NAME = "<timestamp>"
"""Stands for the new snapshot's name, which the clock gives when the run takes it."""


class SyncStepKind(StrEnum):
    """A step of a sync's run that executes a command."""

    MKDIR_SNAPSHOT = "mkdir-snapshot"
    """Create the hard-link snapshot directory rsync writes into."""
    RSYNC = "rsync"
    CREATE_SNAPSHOT = "create-snapshot"
    """Snapshot ``staging/`` read-only (btrfs)."""
    UPDATE_LATEST = "update-latest"
    """Point ``latest`` at the new snapshot."""


@dataclass(frozen=True)
class SyncStep:
    """One step of a sync's plan, and the command line it runs."""

    kind: SyncStepKind
    args: tuple[str, ...]


@dataclass(frozen=True)
class SyncPlan:
    """
    The steps a run takes for one sync, in order.

    *max_snapshots* is the retention pruning applies after a new snapshot, ``None``
    for unlimited or without snapshots.
    """

    sync_slug: str
    snapshot_mode: SnapshotMode
    steps: tuple[SyncStep, ...]
    max_snapshots: int | None

    @property
    def rsync_args(self) -> tuple[str, ...]:
        """Return the rsync command line of the plan."""
        return next(step.args for step in self.steps if step.kind is SyncStepKind.RSYNC)

    @property
    def snapshot_steps(self) -> tuple[SyncStep, ...]:
        """Return the steps that make and publish the snapshot, in order."""
        return tuple(step for step in self.steps if step.kind is not SyncStepKind.RSYNC)


def plan_sync(
    status: SyncStatus,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
) -> SyncPlan:
    """
    Return the steps a run takes for the sync *status* describes.

    Raises :class:`KeyError` when a remote volume the sync touches is missing from
    *resolved_endpoints*, as :func:`~nbkp.sync.rsync.build_rsync_command` does: plan
    only the syncs preflight found active.
    """
    sync = status.config
    dst = config.destination_endpoint(sync)
    dest_path = resolve_dest_path(sync, config)
    snapshot = f"{SNAPSHOTS_DIR}/{PLANNED_SNAPSHOT_NAME}"
    update_latest = SyncStep(
        SyncStepKind.UPDATE_LATEST,
        tuple(build_update_latest_args(snapshot, f"{dest_path}/{LATEST_LINK}")),
    )

    def rsync(dest_suffix: str | None, link_dest: str | None = None) -> SyncStep:
        args = build_rsync_command(
            sync,
            config,
            resolved_endpoints=resolved_endpoints,
            dest_suffix=dest_suffix,
            link_dest=link_dest,
        )
        return SyncStep(SyncStepKind.RSYNC, tuple(args))

    match dst.snapshot_mode:
        case "btrfs":
            create = build_create_snapshot_args(
                f"{dest_path}/{STAGING_DIR}",
                f"{dest_path}/{snapshot}",
            )
            steps = (
                rsync(STAGING_DIR),
                SyncStep(SyncStepKind.CREATE_SNAPSHOT, tuple(create)),
                update_latest,
            )
        case "hard-link":
            latest = status.destination_latest_snapshot
            mkdir = build_mkdir_snapshot_args(f"{dest_path}/{snapshot}")
            steps = (
                SyncStep(SyncStepKind.MKDIR_SNAPSHOT, tuple(mkdir)),
                rsync(
                    hard_link_dest_suffix(PLANNED_SNAPSHOT_NAME),
                    hard_link_link_dest(latest.name if latest else None),
                ),
                update_latest,
            )
        case "none":
            steps = (rsync(None),)
    return SyncPlan(sync.slug, dst.snapshot_mode, steps, dst.max_snapshots)
