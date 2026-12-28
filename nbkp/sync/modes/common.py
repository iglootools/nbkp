"""What every sync mode shares: the run's context, the transfer, and its results."""

import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from nbkp.config import Config, RsyncSyncConfig, SyncConfig
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors
from nbkp.snapshotengine.errors import SnapshotOperationError
from nbkp.sync.results import (
    SnapshotFailure,
    SyncFailureKind,
    SyncResult,
    SyncWarning,
    SyncWarningKind,
)
from nbkp.syncengine.process import ProcessRunner, run_local_process
from nbkp.syncengine.rsync.command import (
    RSYNC_VANISHED_FILES_EXIT,
    ProgressMode,
    run_rsync,
)


class RsyncRunner(Protocol):
    """
    Runs rsync for a sync.

    :func:`~nbkp.syncengine.rsync.command.run_rsync` in production, a fake in tests.
    """

    def __call__(
        self,
        sync: RsyncSyncConfig,
        config: Config,
        *,
        dry_run: bool,
        link_dest: str | None,
        progress: ProgressMode | None,
        on_output: Callable[[str], None] | None,
        resolved_endpoints: ResolvedEndpoints,
        dest_suffix: str | None,
    ) -> subprocess.CompletedProcess[str]:
        """
        Run rsync for *sync* and return its result; a non-zero exit is not raised.

        *on_output* receives rsync's output as it streams, when given.
        """
        ...


@dataclass(frozen=True)
class RunContext:
    """
    What a sync mode needs to run a sync.

    *rsync*, *run_process* (the other engines' commands) and *run_command* reach the
    volume hosts; tests replace them with fakes instead of patching the transport.
    """

    config: Config
    progress: ProgressMode | None
    prune: bool
    on_sync_output: Callable[[str], None] | None
    resolved_endpoints: ResolvedEndpoints
    clock: Callable[[], datetime]
    platform: str
    rsync: RsyncRunner = run_rsync
    run_process: ProcessRunner = run_local_process
    run_command: VolumeCommandRunner = run_on_volume
    credential_fn: CredentialFn = no_credential_fn


@dataclass(frozen=True)
class Transfer:
    """
    A sync's engine that ran and succeeded: its process, and its warnings.

    *proc* is ``None`` when there was nothing to run: see :data:`NOTHING_TO_TRANSFER`,
    and a dry run of what cannot be previewed.
    """

    proc: subprocess.CompletedProcess[str] | None
    warnings: tuple[SyncWarning, ...] = ()


NOTHING_TO_TRANSFER = Transfer(None)
"""The transfer of a sync that only takes a snapshot of its source."""


def rsync_step(
    sync: RsyncSyncConfig,
    ctx: RunContext,
    *,
    dest_suffix: str | None,
    link_dest: str | None,
    dry_run: bool,
) -> Transfer | SyncResult:
    """
    Run rsync, with ``--dry-run`` when *dry_run*.

    Exit code 24 (files vanished during the transfer) succeeds when the sync's
    ``vanished-files`` is ``warn``, and gives a warning.
    """
    try:
        proc = ctx.rsync(
            sync,
            ctx.config,
            dry_run=dry_run,
            link_dest=link_dest,
            progress=ctx.progress,
            on_output=ctx.on_sync_output,
            resolved_endpoints=ctx.resolved_endpoints,
            dest_suffix=dest_suffix,
        )
    # A transport-level failure (SSH, spawn, DNS) becomes a failed SyncResult so
    # the caller reports per-sync status instead of aborting the whole run.
    # Programming errors still propagate.
    except ssh_connection_errors() as e:
        return SyncResult.failed(
            sync.slug,
            failure=SyncFailureKind.RSYNC,
            transport_error=str(e),
        )
    if not _rsync_accepted(sync, proc.returncode):
        return SyncResult.failed(
            sync.slug,
            failure=SyncFailureKind.RSYNC,
            exit_code=proc.returncode,
            output=process_output(proc),
        )
    else:
        return Transfer(proc, _rsync_warnings(proc))


def _rsync_accepted(sync: RsyncSyncConfig, returncode: int) -> bool:
    """Return whether rsync's *returncode* lets the sync carry on."""
    match returncode:
        case 0:
            return True
        case code if code == RSYNC_VANISHED_FILES_EXIT:
            return sync.rsync_options.vanished_files == "warn"
        case _:
            return False


def _rsync_warnings(proc: subprocess.CompletedProcess[str]) -> tuple[SyncWarning, ...]:
    """Return the warnings of an rsync run :func:`_rsync_accepted` accepts."""
    if proc.returncode == RSYNC_VANISHED_FILES_EXIT:
        return (
            SyncWarning(
                kind=SyncWarningKind.VANISHED_FILES,
                exit_code=proc.returncode,
            ),
        )
    else:
        return ()


def transfer_succeeded(
    sync: SyncConfig,
    transfer: Transfer,
    *,
    snapshot_path: str | None = None,
    pruned_paths: tuple[str, ...] | None = None,
    warnings: tuple[SyncWarning, ...] = (),
) -> SyncResult:
    """
    Return the result of a sync whose *transfer* succeeded.

    It carries the transfer's warnings before *warnings*.
    """
    return SyncResult.succeeded(
        sync.slug,
        proc=transfer.proc,
        snapshot_path=snapshot_path,
        pruned_paths=pruned_paths,
        warnings=(*transfer.warnings, *warnings),
    )


def process_output(proc: subprocess.CompletedProcess[str]) -> str:
    """
    Return the stdout and stderr of an engine's process.

    :func:`~nbkp.syncengine.process.run_local_process` merges them into stdout (with
    an empty stderr); another runner may return them apart.
    """
    return proc.stdout + proc.stderr


def failed_after_transfer(
    sync: SyncConfig,
    transfer: Transfer,
    failure: SyncFailureKind,
    error: SnapshotOperationError,
) -> SyncResult:
    """
    Return the failed result of a step after *transfer*, keeping its output.

    *failure* names the step and *error* is how it failed.
    """
    return SyncResult.failed(
        sync.slug,
        failure=failure,
        snapshot_failure=SnapshotFailure.from_error(error),
        exit_code=transfer.proc.returncode if transfer.proc is not None else None,
        output=process_output(transfer.proc) if transfer.proc is not None else "",
        warnings=transfer.warnings,
    )
