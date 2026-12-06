"""
The sync modes: plain, hard-link snapshots and btrfs snapshots.

A plain or btrfs sync carries out its plan through :mod:`.steps`; a hard-link sync
still runs through :func:`~.hardlink.run_hard_link_sync`.
"""

from nbkp.preflight import SyncStatus
from nbkp.sync.modes.common import RsyncRunner, RunContext
from nbkp.sync.modes.hardlink import run_hard_link_sync
from nbkp.sync.modes.steps import EXECUTE, PREVIEW, SyncSteps, carry_out_plan
from nbkp.sync.plan import SyncPlan
from nbkp.sync.results import SyncResult

__all__ = [
    "EXECUTE",
    "PREVIEW",
    "RsyncRunner",
    "RunContext",
    "SyncSteps",
    "run_single_sync",
]


def run_single_sync(
    status: SyncStatus,
    plan: SyncPlan,
    ctx: RunContext,
    steps: SyncSteps,
) -> SyncResult:
    """
    Carry out *plan* for the sync *status* describes, through *steps*.

    Return its result, as a real run gives it; a failed step is reported in the
    result, not raised.
    """
    sync = status.config
    match plan.snapshot_mode:
        case "hard-link":
            dst = ctx.config.destination_endpoint(sync)
            return run_hard_link_sync(status, dst, ctx)
        case "btrfs" | "none":
            return carry_out_plan(plan, sync, ctx, steps)
