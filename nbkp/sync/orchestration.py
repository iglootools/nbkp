"""
Sync orchestration: run every selected sync in dependency order.

Decides, per sync, whether to run it, skip it (inactive or broken at
preflight, or its service is by now) or cancel it (an upstream did not succeed), and
delegates the run
itself to the sync's snapshot mode (:mod:`.modes`), which carries out the sync's
plan: every step on a real run, only each step's read-only preview on a dry run.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

from nbkp.config import Config, RcloneSyncConfig, SyncSlug
from nbkp.credentials import (
    CredentialError,
    CredentialFn,
    no_credential_fn,
)
from nbkp.ordering.graph import sort_syncs
from nbkp.policy import Strictness
from nbkp.preflight import SyncErrorKind, SyncStatus
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.sync.modes import EXECUTE, PREVIEW, RsyncRunner, RunContext, carry_out_plan
from nbkp.sync.plan import SyncPlan, plan_sync
from nbkp.sync.results import (
    DISABLED_FAILURES,
    RUNTIME_FAILURES,
    SyncFailureKind,
    SyncResult,
    SyncWarning,
    SyncWarningKind,
)
from nbkp.syncengine.engines import check_service, has_service_check
from nbkp.syncengine.process import ProcessRunner, run_local_process
from nbkp.syncengine.rclone.sharing import declared_overlaps
from nbkp.syncengine.rsync.command import ProgressMode, run_rsync
from nbkp.syncengine.service import RefusalKind


def _skip_kind(status: SyncStatus) -> SyncFailureKind:
    if SyncErrorKind.DISABLED in status.errors:
        return SyncFailureKind.DISABLED
    elif SyncErrorKind.DRY_RUN_SRC_EP_SNAPSHOT_PENDING in status.errors:
        return SyncFailureKind.DRY_RUN_PENDING
    elif status.is_expected_inactive():
        return SyncFailureKind.INACTIVE
    else:
        return SyncFailureKind.PREFLIGHT


def _blocks_downstream(result: SyncResult) -> bool:
    """Dry-run-pending skips do not cascade: a real run would succeed."""
    return not result.success and result.failure is not SyncFailureKind.DRY_RUN_PENDING


def _cancellation(
    slug: SyncSlug,
    upstreams: set[SyncSlug],
    results: dict[SyncSlug, SyncResult],
    *,
    dry_run: bool,
) -> SyncResult | None:
    """
    Return a cancelled result when an upstream did not succeed, else ``None``.

    A failed upstream takes precedence over a skipped one, and a skipped one
    over a disabled one, so the cancellation is as severe as its most severe
    root cause: fatal whenever one is a runtime failure, never fatal when
    every one is a disabled sync.
    """
    blocking = [
        results[u] for u in upstreams if u in results and _blocks_downstream(results[u])
    ]
    failed = sorted(r.sync_slug for r in blocking if r.failure in RUNTIME_FAILURES)
    skipped = sorted(
        r.sync_slug for r in blocking if r.failure not in DISABLED_FAILURES
    )
    disabled = sorted(r.sync_slug for r in blocking)
    match (failed, skipped, disabled):
        case ([first, *_], _, _):
            return SyncResult.cancelled(
                slug,
                dry_run=dry_run,
                failure=SyncFailureKind.UPSTREAM_FAILED,
                upstream=first,
            )
        case ([], [first, *_], _):
            return SyncResult.cancelled(
                slug,
                dry_run=dry_run,
                failure=SyncFailureKind.UPSTREAM_SKIPPED,
                upstream=first,
            )
        case ([], [], [first, *_]):
            return SyncResult.cancelled(
                slug,
                dry_run=dry_run,
                failure=SyncFailureKind.UPSTREAM_DISABLED,
                upstream=first,
            )
        case _:
            return None


def _execute_or_skip(
    status: SyncStatus,
    plans: Mapping[SyncSlug, SyncPlan],
    upstreams: set[SyncSlug],
    results: dict[SyncSlug, SyncResult],
    ctx: RunContext,
    *,
    dry_run: bool,
) -> SyncResult:
    cancellation = _cancellation(status.slug, upstreams, results, dry_run=dry_run)
    if cancellation is not None:
        return cancellation
    current = (
        _with_service_asked_again(status, ctx, dry_run=dry_run)
        if status.active
        else status
    )
    if current.active:
        return _attempt(
            current,
            plans[current.slug],
            ctx,
            dry_run=dry_run,
        ).with_warnings(_folder_warnings(current, ctx.config))
    else:
        # With cascade errors, the errors are self-describing: sync-level
        # errors plus pointers to the inactive lower layers.
        return SyncResult.skipped(
            current.slug,
            dry_run=dry_run,
            failure=_skip_kind(current),
            preflight_errors=tuple(current.errors),
            service_refusal=current.service_refusal,
        )


def _folder_warnings(status: SyncStatus, config: Config) -> tuple[SyncWarning, ...]:
    """Return what to say of a folder on a service, though the sync wrote to it."""
    sync = status.config
    overlaps = (
        declared_overlaps(sync, config) if isinstance(sync, RcloneSyncConfig) else ()
    )
    return (
        *_not_marked_warnings(status),
        *(
            SyncWarning(
                kind=SyncWarningKind.FOLDER_OVERLAP,
                other_sync=slug,
                path=sharing.detail,
                other_path=sharing.same_as or None,
            )
            for slug, sharing in overlaps
        ),
    )


def _not_marked_warnings(status: SyncStatus) -> tuple[SyncWarning, ...]:
    """Return what a dry run says of a folder that a run would not write to."""
    match status.refusal_kind:
        case (
            RefusalKind.SENTINEL_MISSING
            | RefusalKind.SENTINEL_OF_ANOTHER_SYNC
            | RefusalKind.SENTINEL_SHARED_UNSAFELY
            | RefusalKind.SENTINEL_UNREADABLE
        ):
            return (SyncWarning(kind=SyncWarningKind.FOLDER_NOT_MARKED),)
        case _:
            return ()


def _with_service_asked_again(
    status: SyncStatus,
    ctx: RunContext,
    *,
    dry_run: bool,
) -> SyncStatus:
    """
    Return *status* with what the sync's service answers now.

    Preflight asked before the first sync, which may be hours ago (docs/internals.md,
    "Asking a service again before its sync").
    """
    if not has_service_check(status.config, ctx.config):
        return status
    try:
        answer = check_service(
            status.config,
            ctx.config,
            ctx.resolved_endpoints,
            credential_fn=ctx.credential_fn,
            run=ctx.run_command,
        )
    except CredentialError:
        # The sync needs it too, and reports it.
        return status
    return status.with_answer(answer, dry_run=dry_run)


def _attempt(
    status: SyncStatus,
    plan: SyncPlan,
    ctx: RunContext,
    *,
    dry_run: bool,
) -> SyncResult:
    """Carry out *plan*, or on a dry run each step's preview, labelling the result."""
    match dry_run:
        case True:
            return carry_out_plan(plan, status.config, ctx, PREVIEW).as_dry_run()
        case False:
            return carry_out_plan(plan, status.config, ctx, EXECUTE)


@dataclass(frozen=True)
class RunOptions:
    """
    How a run executes its syncs, chosen once at the entry point.

    *clock* names snapshots (read once per snapshot-enabled sync) and
    *platform* (``sys.platform``) decides the macOS-safe snapshot name form.
    *resolved_endpoints* maps each remote volume to its endpoint (``{}`` for a
    local-only config).  *only_syncs* selects syncs (all when ``None``).  *rsync*,
    *run_process* and *run_command* run the transfers and the commands on the volume
    hosts; tests replace them with fakes instead of patching the transport.
    *credential_fn* retrieves the credentials of the syncs that have some:
    :func:`~nbkp.backup.pipeline.run_backup` sets its session's.
    """

    clock: Callable[[], datetime]
    platform: str
    resolved_endpoints: ResolvedEndpoints
    strictness: Strictness = Strictness.IGNORE_INACTIVE
    dry_run: bool = False
    only_syncs: list[SyncSlug] | None = None
    progress: ProgressMode | None = None
    prune: bool = True
    rsync: RsyncRunner = run_rsync
    run_process: ProcessRunner = run_local_process
    run_command: VolumeCommandRunner = run_on_volume
    credential_fn: CredentialFn = no_credential_fn


def select_syncs(
    sync_statuses: dict[SyncSlug, SyncStatus],
    options: RunOptions,
) -> dict[SyncSlug, SyncStatus]:
    """Return the statuses of the syncs *options* selects (all when none is named)."""
    only_syncs = options.only_syncs
    return {
        s: st
        for s, st in sync_statuses.items()
        if only_syncs is None or s in only_syncs
    }


def plan_syncs(
    config: Config,
    sync_statuses: dict[SyncSlug, SyncStatus],
    options: RunOptions,
) -> dict[SyncSlug, SyncPlan]:
    """Return the plan of each sync *options* selects and preflight found active."""
    return {
        slug: plan_sync(
            status,
            config,
            options.resolved_endpoints,
            prune=options.prune,
            platform=options.platform,
        )
        for slug, status in select_syncs(sync_statuses, options).items()
        if status.active
    }


def run_all_syncs(
    config: Config,
    sync_statuses: dict[SyncSlug, SyncStatus],
    options: RunOptions,
    plans: Mapping[SyncSlug, SyncPlan],
    *,
    on_sync_output: Callable[[str], None] | None = None,
    on_sync_start: Callable[[SyncSlug], None] | None = None,
    on_sync_end: Callable[[SyncSlug, SyncResult], None] | None = None,
) -> list[SyncResult]:
    """
    Run all (or selected) syncs in dependency order.

    Expects pre-computed sync statuses from ``check_all_syncs``, and the plan of each
    selected active sync from :func:`plan_syncs`, which each carries out.
    """
    selected = select_syncs(sync_statuses, options)
    selected_syncs = {s: config.syncs[s] for s in selected}
    predecessors = config.sync_predecessors(selected_syncs)
    ctx = RunContext(
        config=config,
        progress=options.progress,
        prune=options.prune,
        on_sync_output=on_sync_output,
        resolved_endpoints=options.resolved_endpoints,
        clock=options.clock,
        platform=options.platform,
        rsync=options.rsync,
        run_process=options.run_process,
        run_command=options.run_command,
        credential_fn=options.credential_fn,
    )

    # An explicit loop rather than a comprehension: each sync's
    # cancellation depends on the results of the syncs before it in
    # topological order, and the callbacks must fire in that order.
    results: dict[SyncSlug, SyncResult] = {}
    for slug in sort_syncs(config, selected_syncs):
        if on_sync_start:
            on_sync_start(slug)
        result = _execute_or_skip(
            selected[slug],
            plans,
            predecessors.get(slug, set()),
            results,
            ctx,
            dry_run=options.dry_run,
        )
        results[slug] = result
        if on_sync_end:
            on_sync_end(slug, result)
    return list(results.values())
