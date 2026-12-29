"""
Carry out a sync's plan, step by step.

:func:`carry_out_plan` walks the steps of a :class:`~nbkp.sync.plan.SyncPlan` in order,
and does each one through a :class:`SyncSteps`: :data:`EXECUTE` runs it, and
:data:`PREVIEW`, for ``run --dry-run``, runs only its read-only preview (the
engine's own dry run, and the check that a new snapshot would come after ``latest``,
naming a hard-link snapshot's directory without creating it). Both
walk the same plan, so a dry run reports what the run would do. A failed step ends
the sync with a failed result; nothing is raised.
"""

from dataclasses import dataclass, replace
from typing import Protocol

from nbkp.config import SyncConfig, SyncSlug
from nbkp.fsprotocol import STAGING_DIR, Snapshot
from nbkp.snapshotengine.common import (
    prune_oldest_snapshots,
    update_latest_symlink,
)
from nbkp.snapshotengine.engines import engine_of
from nbkp.snapshotengine.errors import SnapshotOperationError, SnapshotPruneError
from nbkp.sync.modes.common import (
    NOTHING_TO_TRANSFER,
    RunContext,
    Transfer,
    failed_after_transfer,
    transfer_succeeded,
)
from nbkp.sync.modes.flush import flush_step
from nbkp.sync.modes.hardlink import (
    discard_snapshot_dir,
    make_snapshot_dir,
    name_snapshot_dir,
)
from nbkp.sync.modes.orphans import clean_up_orphans
from nbkp.sync.modes.staging import check_snapshot, take_snapshot
from nbkp.sync.modes.transfer import transfer_step
from nbkp.sync.plan import SyncPlan, SyncStep, SyncStepKind, TransferTarget
from nbkp.sync.results import (
    SnapshotFailure,
    SyncFailureKind,
    SyncResult,
    SyncWarning,
    SyncWarningKind,
)
from nbkp.syncengine.rsync.command import hard_link_dest_suffix


class PlanStepOrderError(ValueError):
    """A plan whose steps come in an order the run cannot carry out: a bug."""

    def __init__(self, sync_slug: SyncSlug, step: SyncStepKind) -> None:
        """Note that *step* of *sync_slug*'s plan lacks what an earlier step gives."""
        super().__init__(f"{sync_slug}: {step} lacks what an earlier step gives")
        self.sync_slug = sync_slug
        self.step = step


class SyncSteps(Protocol):
    """How each kind of step is done: carried out (:data:`EXECUTE`) or previewed."""

    def transfer(
        self,
        sync: SyncConfig,
        ctx: RunContext,
        *,
        dest_suffix: str | None,
        link_dest: str | None,
    ) -> Transfer | SyncResult:
        """Run the sync's engine; a failed result when it does not succeed."""
        ...

    def flush(
        self,
        step: SyncStep,
        sync: SyncConfig,
        transfer: Transfer,
        ctx: RunContext,
    ) -> SyncResult | None:
        """Write to the disk what *transfer* wrote; a failed result when it cannot."""
        ...

    def clean_up_orphans(
        self,
        sync: SyncConfig,
        ctx: RunContext,
    ) -> tuple[SyncWarning, ...] | SyncResult:
        """Remove the snapshots failed syncs left: its warnings, or a failed result."""
        ...

    def make_snapshot_dir(
        self,
        sync: SyncConfig,
        latest: Snapshot | None,
        ctx: RunContext,
    ) -> str:
        """
        Return the new hard-link snapshot's directory, created unless previewed.

        Raises :class:`~nbkp.snapshotengine.errors.SnapshotOperationError` when the
        snapshot would not come after *latest*, or cannot be created.
        """
        ...

    def discard_snapshot_dir(
        self,
        sync: SyncConfig,
        snapshot_path: str,
        ctx: RunContext,
    ) -> tuple[SyncWarning, ...]:
        """Remove the snapshot dir a failed transfer left; a warning if it stays."""
        ...

    def create_snapshot(
        self,
        sync: SyncConfig,
        plan: SyncPlan,
        ctx: RunContext,
    ) -> str | None:
        """
        Snapshot what the sync captures, and return its path; ``None`` when previewed.

        Raises :class:`~nbkp.snapshotengine.errors.SnapshotOperationError` when the
        snapshot would not come after *plan*'s ``latest``, or cannot be taken.
        """
        ...

    def update_latest(
        self,
        sync: SyncConfig,
        snapshot_path: str | None,
        ctx: RunContext,
    ) -> bool:
        """
        Point ``latest`` at *snapshot_path*; return whether it was.

        Raises :class:`~nbkp.snapshotengine.errors.SnapshotOperationError` when it
        fails.
        """
        ...

    def prune(
        self,
        sync: SyncConfig,
        plan: SyncPlan,
        ctx: RunContext,
    ) -> tuple[tuple[str, ...] | None, tuple[SyncWarning, ...]]:
        """Return what pruning deleted (``None`` if not run), and its warnings."""
        ...


class _Executing:
    """Carry out each step."""

    def clean_up_orphans(
        self,
        sync: SyncConfig,
        ctx: RunContext,
    ) -> tuple[SyncWarning, ...] | SyncResult:
        return clean_up_orphans(sync, ctx)

    def make_snapshot_dir(
        self,
        sync: SyncConfig,
        latest: Snapshot | None,
        ctx: RunContext,
    ) -> str:
        return make_snapshot_dir(sync, latest, ctx)

    def discard_snapshot_dir(
        self,
        sync: SyncConfig,
        snapshot_path: str,
        ctx: RunContext,
    ) -> tuple[SyncWarning, ...]:
        return discard_snapshot_dir(snapshot_path, sync, ctx)

    def transfer(
        self,
        sync: SyncConfig,
        ctx: RunContext,
        *,
        dest_suffix: str | None,
        link_dest: str | None,
    ) -> Transfer | SyncResult:
        return transfer_step(
            sync,
            ctx,
            dest_suffix=dest_suffix,
            link_dest=link_dest,
            dry_run=False,
        )

    def flush(
        self,
        step: SyncStep,
        sync: SyncConfig,
        transfer: Transfer,
        ctx: RunContext,
    ) -> SyncResult | None:
        return flush_step(step.args, sync, transfer, ctx)

    def create_snapshot(
        self,
        sync: SyncConfig,
        plan: SyncPlan,
        ctx: RunContext,
    ) -> str | None:
        engine = engine_of(plan.snapshot_mode)
        if engine is None or engine.create_snapshot is None:
            raise PlanStepOrderError(sync.slug, SyncStepKind.CREATE_SNAPSHOT)
        return take_snapshot(sync, engine.create_snapshot, plan.latest, ctx)

    def update_latest(
        self,
        sync: SyncConfig,
        snapshot_path: str | None,
        ctx: RunContext,
    ) -> bool:
        if snapshot_path is None:
            raise PlanStepOrderError(sync.slug, SyncStepKind.UPDATE_LATEST)
        update_latest_symlink(
            sync,
            ctx.config,
            Snapshot.from_path(snapshot_path),
            resolved_endpoints=ctx.resolved_endpoints,
            run=ctx.run_command,
        )
        return True

    def prune(
        self,
        sync: SyncConfig,
        plan: SyncPlan,
        ctx: RunContext,
    ) -> tuple[tuple[str, ...] | None, tuple[SyncWarning, ...]]:
        """
        Best-effort retention after a successful snapshot.

        The new snapshot is complete and ``latest`` points to it, so a pruning
        failure only leaves extra snapshots behind: it becomes a warning, not a
        failed sync, and never aborts the remaining syncs.
        """
        engine = engine_of(plan.snapshot_mode)
        if plan.max_snapshots is None or engine is None:
            raise PlanStepOrderError(sync.slug, SyncStepKind.PRUNE)
        try:
            pruned = prune_oldest_snapshots(
                sync,
                ctx.config,
                plan.max_snapshots,
                engine.delete_snapshot,
                resolved_endpoints=ctx.resolved_endpoints,
                run=ctx.run_command,
            )
            return (tuple(pruned), ())
        except SnapshotOperationError as e:
            warning = SyncWarning.snapshot_failed(SyncWarningKind.PRUNE, e)
            deleted = e.deleted if isinstance(e, SnapshotPruneError) else None
            return (deleted, (warning,))


class _Previewing:
    """Run each step's read-only preview, and nothing that changes the destination."""

    def clean_up_orphans(
        self,
        sync: SyncConfig,  # noqa: ARG002 -- SyncSteps' signature
        ctx: RunContext,  # noqa: ARG002 -- SyncSteps' signature
    ) -> tuple[SyncWarning, ...] | SyncResult:
        return ()

    def make_snapshot_dir(
        self,
        sync: SyncConfig,
        latest: Snapshot | None,
        ctx: RunContext,
    ) -> str:
        """Name the directory without creating it, so the preview writes into it."""
        return name_snapshot_dir(sync, latest, ctx)

    def discard_snapshot_dir(
        self,
        sync: SyncConfig,  # noqa: ARG002 -- SyncSteps' signature
        snapshot_path: str,  # noqa: ARG002 -- SyncSteps' signature
        ctx: RunContext,  # noqa: ARG002 -- SyncSteps' signature
    ) -> tuple[SyncWarning, ...]:
        return ()

    def transfer(
        self,
        sync: SyncConfig,
        ctx: RunContext,
        *,
        dest_suffix: str | None,
        link_dest: str | None,
    ) -> Transfer | SyncResult:
        return transfer_step(
            sync,
            ctx,
            dest_suffix=dest_suffix,
            link_dest=link_dest,
            dry_run=True,
        )

    def flush(
        self,
        step: SyncStep,  # noqa: ARG002 -- SyncSteps' signature
        sync: SyncConfig,  # noqa: ARG002 -- SyncSteps' signature
        transfer: Transfer,  # noqa: ARG002 -- SyncSteps' signature
        ctx: RunContext,  # noqa: ARG002 -- SyncSteps' signature
    ) -> SyncResult | None:
        return None

    def create_snapshot(
        self,
        sync: SyncConfig,
        plan: SyncPlan,
        ctx: RunContext,
    ) -> str | None:
        """Check that it would come after ``latest``: the check only reads."""
        check_snapshot(sync, plan.latest, ctx)
        return None

    def update_latest(
        self,
        sync: SyncConfig,  # noqa: ARG002 -- SyncSteps' signature
        snapshot_path: str | None,  # noqa: ARG002 -- SyncSteps' signature
        ctx: RunContext,  # noqa: ARG002 -- SyncSteps' signature
    ) -> bool:
        return False

    def prune(
        self,
        sync: SyncConfig,  # noqa: ARG002 -- SyncSteps' signature
        plan: SyncPlan,  # noqa: ARG002 -- SyncSteps' signature
        ctx: RunContext,  # noqa: ARG002 -- SyncSteps' signature
    ) -> tuple[tuple[str, ...] | None, tuple[SyncWarning, ...]]:
        return (None, ())


EXECUTE: SyncSteps = _Executing()
"""Carry out every step of the plan."""
PREVIEW: SyncSteps = _Previewing()
"""Run only each step's read-only preview, for ``run --dry-run``."""


@dataclass(frozen=True)
class _Progress:
    """What the steps carried out so far gave."""

    transfer: Transfer | None = None
    snapshot_path: str | None = None
    published: bool = False
    pruned: tuple[str, ...] | None = None
    warnings: tuple[SyncWarning, ...] = ()
    """The warnings of the steps after the transfer, which follow its own."""
    cleanup_warnings: tuple[SyncWarning, ...] = ()
    """Orphan cleanup's warnings, which every result lists last."""


def carry_out_plan(
    plan: SyncPlan,
    sync: SyncConfig,
    ctx: RunContext,
    steps: SyncSteps,
) -> SyncResult:
    """
    Do each step of *plan* through *steps*, and return the sync's result.

    The first step that fails ends the sync with its failed result.
    """
    transfers = any(step.kind is SyncStepKind.TRANSFER for step in plan.steps)
    progress = _Progress(transfer=None if transfers else NOTHING_TO_TRANSFER)
    # A loop rather than a fold: the first failed step ends the sync.
    for step in plan.steps:
        match _carry_out_step(
            step,
            progress,
            plan=plan,
            sync=sync,
            steps=steps,
            ctx=ctx,
        ):
            case SyncResult() as failure:
                return failure.with_warnings(
                    (
                        *progress.cleanup_warnings,
                        *_after_failure(step, sync, progress, steps, ctx),
                    ),
                )
            case next_progress:
                progress = next_progress
    return transfer_succeeded(
        sync,
        _done_transfer(sync, progress, SyncStepKind.TRANSFER),
        snapshot_path=progress.snapshot_path if progress.published else None,
        pruned_paths=progress.pruned,
        warnings=progress.warnings,
    ).with_warnings(progress.cleanup_warnings)


def _after_failure(
    step: SyncStep,
    sync: SyncConfig,
    progress: _Progress,
    steps: SyncSteps,
    ctx: RunContext,
) -> tuple[SyncWarning, ...]:
    """
    Undo what a failed *step* leaves half-done, and return the warnings of doing so.

    A failed transfer into a new hard-link snapshot discards the directory, so that it
    never becomes ``latest``.
    """
    match (step.transfer_target, progress.snapshot_path):
        case (TransferTarget.NEW_SNAPSHOT, str() as snapshot_path):
            return steps.discard_snapshot_dir(sync, snapshot_path, ctx)
        case _:
            return ()


def _carry_out_step(
    step: SyncStep,
    progress: _Progress,
    *,
    plan: SyncPlan,
    sync: SyncConfig,
    steps: SyncSteps,
    ctx: RunContext,
) -> _Progress | SyncResult:
    match step.kind:
        case SyncStepKind.TRANSFER:
            return _transfer(step, sync, progress, steps, ctx)
        case SyncStepKind.FLUSH:
            transfer = _done_transfer(sync, progress, SyncStepKind.FLUSH)
            return steps.flush(step, sync, transfer, ctx) or progress
        case SyncStepKind.CREATE_SNAPSHOT:
            return _create_snapshot(plan, sync, progress, steps, ctx)
        case SyncStepKind.UPDATE_LATEST:
            return _update_latest(sync, progress, steps, ctx)
        case SyncStepKind.PRUNE:
            pruned, warnings = steps.prune(sync, plan, ctx)
            return replace(
                progress,
                pruned=pruned,
                warnings=(*progress.warnings, *warnings),
            )
        case SyncStepKind.CLEANUP_ORPHANS:
            match steps.clean_up_orphans(sync, ctx):
                case SyncResult() as failure:
                    return failure
                case warnings:
                    return replace(progress, cleanup_warnings=warnings)
        case SyncStepKind.MKDIR_SNAPSHOT:
            return _make_snapshot_dir(plan, sync, progress, steps, ctx)


def _transfer(
    step: SyncStep,
    sync: SyncConfig,
    progress: _Progress,
    steps: SyncSteps,
    ctx: RunContext,
) -> _Progress | SyncResult:
    match steps.transfer(
        sync,
        ctx,
        dest_suffix=_dest_suffix(step, sync, progress),
        link_dest=step.link_dest,
    ):
        case SyncResult() as failure:
            return failure
        case transfer:
            return replace(progress, transfer=transfer)


def _dest_suffix(step: SyncStep, sync: SyncConfig, progress: _Progress) -> str | None:
    """Return where under the destination the ``TRANSFER`` *step* writes."""
    match (step.transfer_target, progress.snapshot_path):
        case (TransferTarget.DESTINATION, _):
            return None
        case (TransferTarget.STAGING, _):
            return STAGING_DIR
        case (TransferTarget.NEW_SNAPSHOT, str() as snapshot_path):
            return hard_link_dest_suffix(Snapshot.from_path(snapshot_path).name)
        case _:
            raise PlanStepOrderError(sync.slug, SyncStepKind.TRANSFER)


def _make_snapshot_dir(
    plan: SyncPlan,
    sync: SyncConfig,
    progress: _Progress,
    steps: SyncSteps,
    ctx: RunContext,
) -> _Progress | SyncResult:
    try:
        snapshot_path = steps.make_snapshot_dir(sync, plan.latest, ctx)
    except SnapshotOperationError as e:
        return SyncResult.failed(
            sync.slug,
            failure=SyncFailureKind.MKDIR,
            snapshot_failure=SnapshotFailure.from_error(e),
        )
    else:
        return replace(progress, snapshot_path=snapshot_path)


def _create_snapshot(
    plan: SyncPlan,
    sync: SyncConfig,
    progress: _Progress,
    steps: SyncSteps,
    ctx: RunContext,
) -> _Progress | SyncResult:
    transfer = _done_transfer(sync, progress, SyncStepKind.CREATE_SNAPSHOT)
    try:
        snapshot_path = steps.create_snapshot(sync, plan, ctx)
    except SnapshotOperationError as e:
        return failed_after_transfer(sync, transfer, SyncFailureKind.SNAPSHOT, e)
    else:
        return replace(progress, snapshot_path=snapshot_path)


def _update_latest(
    sync: SyncConfig,
    progress: _Progress,
    steps: SyncSteps,
    ctx: RunContext,
) -> _Progress | SyncResult:
    transfer = _done_transfer(sync, progress, SyncStepKind.UPDATE_LATEST)
    try:
        published = steps.update_latest(sync, progress.snapshot_path, ctx)
    except SnapshotOperationError as e:
        return failed_after_transfer(sync, transfer, SyncFailureKind.SYMLINK, e)
    else:
        return replace(progress, published=published)


def _done_transfer(
    sync: SyncConfig,
    progress: _Progress,
    step: SyncStepKind,
) -> Transfer:
    """Return the transfer, which *step* comes after."""
    if progress.transfer is None:
        raise PlanStepOrderError(sync.slug, step)
    return progress.transfer
