"""The transfer of a sync: running its engine, whichever it is."""

import subprocess
from collections.abc import Callable
from functools import partial

from nbkp.config import (
    BorgSyncConfig,
    CommandSyncConfig,
    DatabaseSyncConfig,
    ForgeSyncConfig,
    GitSyncConfig,
    InPlaceSnapshotSyncConfig,
    RcloneSyncConfig,
    ResticSyncConfig,
    RsyncSyncConfig,
    SyncConfig,
)
from nbkp.credentials import CredentialError
from nbkp.fsprotocol import DESTINATION_SENTINEL, SOURCE_SENTINEL
from nbkp.remote.errors import ssh_connection_errors
from nbkp.remote.probes import VolumeReadError, check_endpoint_sentinel
from nbkp.sync.modes.common import (
    NOTHING_TO_TRANSFER,
    RunContext,
    Transfer,
    process_output,
    rsync_step,
)
from nbkp.sync.results import (
    SyncFailureKind,
    SyncResult,
    SyncWarning,
    SyncWarningKind,
)
from nbkp.syncengine.borg import engine as borg
from nbkp.syncengine.command.command import run_command
from nbkp.syncengine.configfile import ConfigFileError
from nbkp.syncengine.database.engine import dump, inconsistent_dumps
from nbkp.syncengine.forge.mirroring import ForgeListingError, mirror_accounts
from nbkp.syncengine.git.mirror import mirror
from nbkp.syncengine.git.repositories import MirrorNoteKind, parse_notes
from nbkp.syncengine.rclone import engine as rclone
from nbkp.syncengine.restic import engine as restic


def transfer_step(
    sync: SyncConfig,
    ctx: RunContext,
    *,
    dest_suffix: str | None,
    link_dest: str | None = None,
    dry_run: bool,
) -> Transfer | SyncResult:
    """
    Run the sync's engine; a failed :class:`SyncResult` when it does not succeed.

    *dry_run* runs only the engine's read-only preview. *dest_suffix* and *link_dest*
    are where a snapshot mode has the engine write, and what against; a command gets
    its directories from the sync's endpoints.
    """
    match sync:
        case InPlaceSnapshotSyncConfig():
            return NOTHING_TO_TRANSFER
        case RsyncSyncConfig():
            return rsync_step(
                sync,
                ctx,
                dest_suffix=dest_suffix,
                link_dest=link_dest,
                dry_run=dry_run,
            )
        case CommandSyncConfig(dry_run_args=[]) if dry_run:
            # Nothing says how to run it without its effects, so it is only shown.
            return Transfer(None, (SyncWarning(kind=SyncWarningKind.NOT_PREVIEWED),))
        case CommandSyncConfig():
            return _command_step(sync, ctx, dry_run=dry_run)
        case RcloneSyncConfig():
            return _step_keeping_sentinels(
                sync,
                ctx,
                partial(
                    rclone.transfer,
                    sync,
                    ctx.config,
                    dry_run=dry_run,
                    dest_suffix=dest_suffix,
                    on_output=ctx.on_sync_output,
                    resolved_endpoints=ctx.resolved_endpoints,
                    credential_fn=ctx.credential_fn,
                    run_process=ctx.run_process,
                ),
                SyncFailureKind.RCLONE,
            )
        case ResticSyncConfig():
            return _step_keeping_sentinels(
                sync,
                ctx,
                partial(
                    restic.back_up,
                    sync,
                    ctx.config,
                    dry_run=dry_run,
                    on_output=ctx.on_sync_output,
                    resolved_endpoints=ctx.resolved_endpoints,
                    credential_fn=ctx.credential_fn,
                    run_process=ctx.run_process,
                ),
                SyncFailureKind.RESTIC,
            )
        case BorgSyncConfig():
            return _step_keeping_sentinels(
                sync,
                ctx,
                partial(
                    borg.back_up,
                    sync,
                    ctx.config,
                    dry_run=dry_run,
                    on_output=ctx.on_sync_output,
                    resolved_endpoints=ctx.resolved_endpoints,
                    credential_fn=ctx.credential_fn,
                    run_process=ctx.run_process,
                ),
                SyncFailureKind.BORG,
            )
        case DatabaseSyncConfig():
            return _dump_step(sync, ctx, dest_suffix=dest_suffix, dry_run=dry_run)
        case GitSyncConfig() | ForgeSyncConfig():
            return _mirror_step(
                sync,
                ctx,
                dest_suffix=dest_suffix,
                link_dest=link_dest,
                dry_run=dry_run,
            )


def _command_step(
    sync: CommandSyncConfig,
    ctx: RunContext,
    *,
    dry_run: bool,
) -> Transfer | SyncResult:
    """Run the command, with its ``dry-run-args`` when *dry_run*."""
    return _step_keeping_sentinels(
        sync,
        ctx,
        partial(
            run_command,
            sync,
            ctx.config,
            dry_run=dry_run,
            on_output=ctx.on_sync_output,
            resolved_endpoints=ctx.resolved_endpoints,
            credential_fn=ctx.credential_fn,
            run_process=ctx.run_process,
        ),
        SyncFailureKind.COMMAND,
    )


def _dump_step(
    sync: DatabaseSyncConfig,
    ctx: RunContext,
    *,
    dest_suffix: str | None,
    dry_run: bool,
) -> Transfer | SyncResult:
    """Dump the databases, or only list them when *dry_run*."""
    result = _step_keeping_sentinels(
        sync,
        ctx,
        partial(
            dump,
            sync,
            ctx.config,
            dry_run=dry_run,
            dest_suffix=dest_suffix,
            on_output=ctx.on_sync_output,
            resolved_endpoints=ctx.resolved_endpoints,
            credential_fn=ctx.credential_fn,
            run_process=ctx.run_process,
        ),
        SyncFailureKind.DATABASE,
    )
    if isinstance(result, SyncResult) or result.proc is None:
        return result
    names = inconsistent_dumps(process_output(result.proc))
    warning = SyncWarning(kind=SyncWarningKind.DUMP_INCONSISTENT, databases=names)
    return Transfer(result.proc, (warning,)) if names else result


def _step_keeping_sentinels(
    sync: SyncConfig,
    ctx: RunContext,
    run: Callable[[], subprocess.CompletedProcess[str]],
    failure: SyncFailureKind,
) -> Transfer | SyncResult:
    """
    Call *run*, which moves the data of *sync*, and check the sentinels are still there.

    *failure* is the kind of a result where the tool itself failed.
    """
    try:
        proc = run()
        lost = _lost_sentinel(sync, ctx) if proc.returncode == 0 else None
    except CredentialError as e:
        return _credential_failure(sync, e)
    except (ConfigFileError, VolumeReadError, *ssh_connection_errors()) as e:
        return SyncResult.failed(
            sync.slug,
            failure=failure,
            transport_error=str(e),
        )
    if proc.returncode != 0 or lost is not None:
        return SyncResult.failed(
            sync.slug,
            failure=failure if lost is None else SyncFailureKind.SENTINEL_LOST,
            lost_sentinel=lost,
            exit_code=proc.returncode,
            output=process_output(proc),
        )
    else:
        return Transfer(proc)


def _mirror_step(
    sync: GitSyncConfig | ForgeSyncConfig,
    ctx: RunContext,
    *,
    dest_suffix: str | None,
    link_dest: str | None,
    dry_run: bool,
) -> Transfer | SyncResult:
    """Mirror the repositories, or only list them when *dry_run*."""
    match sync:
        case GitSyncConfig():
            run = partial(mirror, sync, ctx.config)
        case ForgeSyncConfig():
            run = partial(mirror_accounts, sync, ctx.config)
    try:
        proc = run(
            dry_run=dry_run,
            dest_suffix=dest_suffix,
            link_dest=link_dest,
            on_output=ctx.on_sync_output,
            resolved_endpoints=ctx.resolved_endpoints,
            credential_fn=ctx.credential_fn,
            run_process=ctx.run_process,
        )
    except CredentialError as e:
        return _credential_failure(sync, e)
    except ForgeListingError as e:
        return SyncResult.failed(
            sync.slug,
            failure=SyncFailureKind.LISTING,
            transport_error=str(e),
        )
    except ssh_connection_errors() as e:
        return SyncResult.failed(
            sync.slug,
            failure=SyncFailureKind.GIT,
            transport_error=str(e),
        )
    if proc.returncode != 0:
        return SyncResult.failed(
            sync.slug,
            failure=SyncFailureKind.GIT,
            exit_code=proc.returncode,
            output=process_output(proc),
        )
    return Transfer(
        proc,
        tuple(
            SyncWarning(kind=_warning_kind(note), mirrors=mirrors)
            for note, mirrors in parse_notes(process_output(proc)).items()
        ),
    )


def _warning_kind(note: MirrorNoteKind) -> SyncWarningKind:
    match note:
        case MirrorNoteKind.KEPT:
            return SyncWarningKind.MIRROR_KEPT
        case MirrorNoteKind.LFS_NOT_INSTALLED:
            return SyncWarningKind.LFS_NOT_INSTALLED
        case MirrorNoteKind.LFS_FILES_GONE:
            return SyncWarningKind.LFS_FILES_GONE


def _credential_failure(sync: SyncConfig, error: CredentialError) -> SyncResult:
    # Preflight retrieved it, unless the provider asks for it only now.
    return SyncResult.failed(
        sync.slug,
        failure=SyncFailureKind.CREDENTIAL,
        missing_credential=error.credential_id,
    )


def _lost_sentinel(sync: SyncConfig, ctx: RunContext) -> str | None:
    """
    Return an endpoint's sentinel that is gone, as ``<endpoint>: <file name>``.

    Preflight found them before the run. rsync is told to leave them alone, but a
    command that mirrors a directory may delete them, and every later run would then
    take the drive for a missing one, and skip the sync without failing.
    """
    config = ctx.config
    sentinels = [
        (config.source_endpoint(sync), SOURCE_SENTINEL),
        (config.destination_endpoint(sync), DESTINATION_SENTINEL),
    ]
    return next(
        (
            f"{endpoint.slug}: {name}"
            for endpoint, name in sentinels
            if endpoint is not None
            and not check_endpoint_sentinel(
                config.volumes[endpoint.volume],
                endpoint.subdir,
                name,
                ctx.resolved_endpoints,
                run=ctx.run_command,
            )
        ),
        None,
    )
