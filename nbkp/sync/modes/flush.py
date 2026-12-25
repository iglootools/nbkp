"""Flush what a sync wrote to its destination's disk."""

from nbkp.config import SyncConfig
from nbkp.remote.errors import ssh_connection_errors
from nbkp.snapshotengine.common import destination_volume
from nbkp.sync.modes.common import RunContext, Transfer, process_output
from nbkp.sync.results import SyncFailureKind, SyncResult


def flush_step(
    args: tuple[str, ...],
    sync: SyncConfig,
    transfer: Transfer,
    ctx: RunContext,
) -> SyncResult | None:
    """
    Run the flush *args* on the destination's host; a failed result when it fails.

    The kernel reports a lost write to one flush only, so it is not run again.
    """
    try:
        proc = ctx.run_command(
            list(args),
            destination_volume(sync, ctx.config),
            ctx.resolved_endpoints,
        )
    # Transport errors, and local ones, both OSError.
    except ssh_connection_errors() as e:
        error = str(e)
    else:
        if proc.returncode == 0:
            return None
        error = proc.stderr.strip() or f"sync exited with code {proc.returncode}"
    return SyncResult.failed(
        sync.slug,
        failure=SyncFailureKind.FLUSH,
        flush_error=error,
        exit_code=transfer.proc.returncode if transfer.proc is not None else None,
        output=process_output(transfer.proc) if transfer.proc is not None else "",
        warnings=transfer.warnings,
    )
