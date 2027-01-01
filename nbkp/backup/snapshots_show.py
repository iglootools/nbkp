"""List each sync's snapshots and its ``latest`` snapshot."""

from nbkp.backup.snapshots_disposition import preflight_disposition
from nbkp.backup.snapshots_models import (
    ShowResult,
    SnapshotResultError,
    SnapshotSkipReason,
)
from nbkp.config import (
    Config,
    InPlaceSnapshotSyncConfig,
    RetentionConfig,
    SnapshotMode,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.policy import Strictness
from nbkp.preflight import SyncStatus
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.snapshotengine.common import list_snapshots, read_latest_symlink
from nbkp.snapshotengine.errors import SnapshotOperationError


def _disposition(
    status: SyncStatus,
    config: Config,
    strictness: Strictness,
) -> tuple[SnapshotSkipReason | None, SnapshotResultError | None]:
    """``(skip_reason, error)``; snapshot-less syncs skip before preflight."""
    match config.destination_endpoint(status.config):
        case None | SyncEndpoint(snapshot_mode="none"):
            return (SnapshotSkipReason.NO_SNAPSHOTS, None)
        case _:
            return preflight_disposition(status, strictness)


def _snapshot_settings(
    status: SyncStatus,
    config: Config,
) -> tuple[SnapshotMode, RetentionConfig | None]:
    """Return the snapshot mode and retention of the sync's destination, if any."""
    match config.destination_endpoint(status.config):
        case SyncEndpoint(snapshot_mode=mode, retention_rules=retention_rules):
            return (mode, retention_rules)
        case None:
            return ("none", None)


def _is_in_place(status: SyncStatus) -> bool:
    return isinstance(status.config, InPlaceSnapshotSyncConfig)


def _read_snapshots(
    slug: SyncSlug,
    status: SyncStatus,
    config: Config,
    resolved: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> ShowResult:
    mode, retention_rules = _snapshot_settings(status, config)
    try:
        return ShowResult(
            sync_slug=slug,
            snapshot_mode=mode,
            in_place=_is_in_place(status),
            snapshots=tuple(list_snapshots(status.config, config, resolved, run=run)),
            latest=read_latest_symlink(
                status.config,
                config,
                resolved_endpoints=resolved,
                run=run,
            ),
            retention_rules=retention_rules,
        )
    except SnapshotOperationError as e:
        return ShowResult(
            sync_slug=slug,
            snapshot_mode=mode,
            in_place=_is_in_place(status),
            snapshots=(),
            latest=None,
            retention_rules=retention_rules,
            error=SnapshotResultError.from_operation(e),
        )


def _process_candidate(
    slug: SyncSlug,
    status: SyncStatus,
    config: Config,
    resolved: ResolvedEndpoints,
    strictness: Strictness,
    *,
    run: VolumeCommandRunner,
) -> ShowResult:
    match _disposition(status, config, strictness):
        case (None, None):
            return _read_snapshots(slug, status, config, resolved, run)
        case (skip_reason, error):
            mode, retention_rules = _snapshot_settings(status, config)
            return ShowResult(
                sync_slug=slug,
                snapshot_mode=mode,
                in_place=_is_in_place(status),
                snapshots=(),
                latest=None,
                retention_rules=retention_rules,
                skip_reason=skip_reason,
                error=error,
            )


def show_all_syncs(
    config: Config,
    sync_statuses: dict[SyncSlug, SyncStatus],
    *,
    resolved_endpoints: ResolvedEndpoints,
    only_syncs: list[SyncSlug] | None = None,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
    run: VolumeCommandRunner = run_on_volume,
) -> list[ShowResult]:
    """Snapshots of each selected sync's destination, read through *run*."""
    resolved = resolved_endpoints
    return [
        _process_candidate(slug, status, config, resolved, strictness, run=run)
        for slug, status in sync_statuses.items()
        if only_syncs is None or slug in only_syncs
    ]
