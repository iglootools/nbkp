"""Delete the snapshots that each sync's ``retention-rules`` does not keep."""

from nbkp.backup.snapshots_disposition import preflight_disposition
from nbkp.backup.snapshots_models import (
    PruneResult,
    SnapshotResultError,
    SnapshotSkipReason,
)
from nbkp.config import Config, RetentionConfig, SyncConfig, SyncEndpoint, SyncSlug
from nbkp.policy import Strictness
from nbkp.preflight import SyncStatus
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.snapshotengine.common import (
    DeleteSnapshotFn,
    delete_snapshots,
    find_prunable_snapshots,
    list_snapshots,
)
from nbkp.snapshotengine.description import EngineDescription
from nbkp.snapshotengine.engines import engine_of
from nbkp.snapshotengine.errors import SnapshotOperationError, SnapshotPruneError


def _config_skip_reason(dst_ep: SyncEndpoint | None) -> SnapshotSkipReason | None:
    """Skip reason that follows from the config alone, before preflight."""
    match dst_ep:
        case None | SyncEndpoint(snapshot_mode="none"):
            return SnapshotSkipReason.NO_SNAPSHOTS
        case SyncEndpoint(retention_rules=None):
            return SnapshotSkipReason.NO_RETENTION
        case _:
            return None


def _count_snapshots(
    sync: SyncConfig,
    config: Config,
    resolved: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> tuple[int | None, SnapshotResultError | None]:
    """``(count, None)``, or ``(None, error)`` when the listing fails."""
    try:
        return (len(list_snapshots(sync, config, resolved, run=run)), None)
    except SnapshotOperationError as e:
        return (None, SnapshotResultError.from_operation(e))


def _skipped(
    slug: SyncSlug,
    status: SyncStatus,
    config: Config,
    resolved: ResolvedEndpoints,
    *,
    dry_run: bool,
    skip_reason: SnapshotSkipReason | None,
    error: SnapshotResultError | None,
    run: VolumeCommandRunner,
) -> PruneResult:
    """
    Return a result for a sync that is not pruned.

    For an active snapshot destination (e.g. no ``retention-rules``), the
    existing snapshots are still counted; a failure to list them is
    reported as the result's error rather than as zero snapshots.
    """
    dst_ep = config.destination_endpoint(status.config)
    countable = (
        status.active
        and error is None
        and dst_ep is not None
        and dst_ep.snapshot_mode != "none"
    )
    kept, count_error = (
        _count_snapshots(status.config, config, resolved, run)
        if countable
        else (0, None)
    )
    return PruneResult(
        sync_slug=slug,
        deleted=(),
        kept=kept,
        dry_run=dry_run,
        skip_reason=skip_reason,
        error=error or count_error,
    )


def _execute_prune(
    slug: SyncSlug,
    sync: SyncConfig,
    delete_fn: DeleteSnapshotFn,
    retention_rules: RetentionConfig,
    config: Config,
    *,
    resolved: ResolvedEndpoints,
    dry_run: bool,
    run: VolumeCommandRunner,
) -> PruneResult:
    """
    Prune *sync*, then count the snapshots left.

    The snapshots to delete are found first; a dry run stops there and reports them.
    The count runs apart from the deletion, so a count that fails never hides the
    snapshots already deleted: it becomes the result's error, with ``kept`` unknown.
    A deletion that fails partway reports the snapshots it removed, and its own
    error, which outranks a failed count.
    """
    try:
        planned = find_prunable_snapshots(
            sync,
            config,
            retention_rules,
            resolved_endpoints=resolved,
            run=run,
        )
        deleted = tuple(
            planned
            if dry_run
            else delete_snapshots(
                sync,
                config,
                planned,
                delete_fn,
                resolved_endpoints=resolved,
                run=run,
            ),
        )
    except SnapshotOperationError as e:
        kept, _ = _count_snapshots(sync, config, resolved, run)
        return PruneResult(
            sync_slug=slug,
            deleted=e.deleted if isinstance(e, SnapshotPruneError) else (),
            kept=kept,
            dry_run=dry_run,
            error=SnapshotResultError.from_operation(e),
        )
    else:
        kept, count_error = _count_snapshots(sync, config, resolved, run)
        return PruneResult(
            sync_slug=slug,
            deleted=deleted,
            kept=kept,
            dry_run=dry_run,
            error=count_error,
        )


def _process_candidate(
    slug: SyncSlug,
    status: SyncStatus,
    config: Config,
    resolved: ResolvedEndpoints,
    *,
    dry_run: bool,
    strictness: Strictness,
    run: VolumeCommandRunner,
) -> PruneResult:
    dst_ep = config.destination_endpoint(status.config)
    config_skip = _config_skip_reason(dst_ep)
    skip_reason, error = (
        (config_skip, None)
        if config_skip is not None
        else preflight_disposition(status, strictness)
    )
    retention_rules = dst_ep.retention_rules if dst_ep is not None else None
    engine = engine_of(dst_ep.snapshot_mode) if dst_ep is not None else None
    match (skip_reason, error, engine, retention_rules):
        case (
            None,
            None,
            EngineDescription() as engine,
            RetentionConfig() as retention_rules,
        ):
            return _execute_prune(
                slug,
                status.config,
                engine.delete_snapshot,
                retention_rules,
                config,
                resolved=resolved,
                dry_run=dry_run,
                run=run,
            )
        case _:
            return _skipped(
                slug,
                status,
                config,
                resolved,
                dry_run=dry_run,
                skip_reason=skip_reason,
                error=error,
                run=run,
            )


def prune_all_syncs(
    config: Config,
    sync_statuses: dict[SyncSlug, SyncStatus],
    *,
    dry_run: bool = False,
    only_syncs: list[SyncSlug] | None = None,
    resolved_endpoints: ResolvedEndpoints,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
    run: VolumeCommandRunner = run_on_volume,
) -> list[PruneResult]:
    """
    Prune each selected sync's destination.

    Every listing and deletion runs through *run*.
    """
    resolved = resolved_endpoints
    return [
        _process_candidate(
            slug,
            status,
            config,
            resolved,
            dry_run=dry_run,
            strictness=strictness,
            run=run,
        )
        for slug, status in sync_statuses.items()
        if only_syncs is None or slug in only_syncs
    ]
