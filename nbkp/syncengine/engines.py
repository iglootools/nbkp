"""What nbkp asks of an engine before a run, whichever engine it is."""

from collections.abc import Mapping

from nbkp.config import (
    BaseSyncConfig,
    BorgSyncConfig,
    CommandSyncConfig,
    Config,
    DatabaseSyncConfig,
    ForgeSyncConfig,
    GitSyncConfig,
    InPlaceSnapshotSyncConfig,
    RcloneSyncConfig,
    ResticSyncConfig,
    RsyncSyncConfig,
    SyncConfig,
)
from nbkp.credentials import CredentialFn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.borg import engine as borg
from nbkp.syncengine.command import availability as command_availability, command
from nbkp.syncengine.database import engine as database
from nbkp.syncengine.forge import mirroring as forge
from nbkp.syncengine.git import mirror
from nbkp.syncengine.git.repositories import LFS_PROGRAM, MINIMUM_GIT_VERSION
from nbkp.syncengine.rclone import check as rclone_check, engine as rclone
from nbkp.syncengine.rclone.mega import MegaReachability
from nbkp.syncengine.restic import engine as restic
from nbkp.syncengine.service import SERVICE_READY, ServiceAnswer, ServiceState
from nbkp.syncengine.versions import Version


def required_programs(sync: SyncConfig, config: Config) -> tuple[str, ...]:
    """
    Return the programs *sync* needs on its host, each once.

    None for rsync, which preflight checks apart: its version matters too.
    """
    match sync:
        case CommandSyncConfig():
            return command.required_programs(sync)
        case GitSyncConfig():
            return mirror.required_programs(sync)
        case ForgeSyncConfig():
            return forge.required_programs(sync)
        case RcloneSyncConfig():
            return (rclone.PROGRAM,)
        case ResticSyncConfig():
            return restic.required_programs(sync, config)
        case BorgSyncConfig():
            return borg.required_programs(sync, config)
        case DatabaseSyncConfig():
            return database.required_programs(sync, config)
        case RsyncSyncConfig():
            return ()
        case InPlaceSnapshotSyncConfig():
            # What its engine runs is a need of the endpoint that has the snapshots.
            return ("find", "mount")


def optional_programs(sync: SyncConfig) -> tuple[str, ...]:
    """
    Return the programs that only some of what *sync* backs up needs, if any.

    Only a run finds out, and warns when one is missing.
    """
    return (
        (LFS_PROGRAM,)
        if isinstance(sync, GitSyncConfig | ForgeSyncConfig) and sync.lfs
        else ()
    )


def minimum_versions(sync: SyncConfig) -> Mapping[str, Version]:
    """
    Return the oldest version that can run *sync*, of the programs where it matters.

    None for rsync, as above, nor for a command, whose needs only its author knows. The
    dump tools have to be as recent as the server, which ``check.sh`` compares.
    """
    match sync:
        case GitSyncConfig() | ForgeSyncConfig():
            return {"git": MINIMUM_GIT_VERSION}
        case RcloneSyncConfig():
            return {rclone.PROGRAM: rclone.MINIMUM_VERSION}
        case ResticSyncConfig():
            return {restic.PROGRAM: restic.MINIMUM_VERSION}
        case BorgSyncConfig():
            return {sync.program: borg.MINIMUM_VERSION}
        case (
            CommandSyncConfig()
            | DatabaseSyncConfig()
            | RsyncSyncConfig()
            | InPlaceSnapshotSyncConfig()
        ):
            return dict[str, Version]()


def version_command(program: str) -> list[str]:
    """Return the command that prints the version of *program*."""
    # restic has no such option.
    return [program, "version" if program == restic.PROGRAM else "--version"]


def required_extra(sync: BaseSyncConfig) -> str | None:
    """Return the optional extra nbkp must be installed with to run *sync*, if any."""
    return forge.EXTRA if isinstance(sync, ForgeSyncConfig) else None


def beta_since(sync: SyncConfig) -> str | None:
    """Return the oldest version for *sync* when its tool is a beta, else nothing."""
    return str(borg.MINIMUM_VERSION) if isinstance(sync, BorgSyncConfig) else None


def has_service_check(sync: SyncConfig, config: Config) -> bool:
    """Return whether :func:`check_service` has anything to run for *sync*."""
    match sync:
        case CommandSyncConfig():
            return bool(sync.available_when or sync.config_files)
        case GitSyncConfig():
            return bool(mirror.server_urls(sync))
        case (
            ForgeSyncConfig()
            | RcloneSyncConfig()
            | ResticSyncConfig()
            | BorgSyncConfig()
        ):
            return True
        case DatabaseSyncConfig():
            return config.service_slug(sync) is not None
        case RsyncSyncConfig() | InPlaceSnapshotSyncConfig():
            return False


def check_needs_credentials(sync: SyncConfig) -> bool:
    """Return whether :func:`check_service` signs in as *sync* does."""
    return isinstance(
        sync,
        RcloneSyncConfig
        | ResticSyncConfig
        | BorgSyncConfig
        | ForgeSyncConfig
        | DatabaseSyncConfig,
    )


def check_service(
    sync: SyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    credential_fn: CredentialFn | None = None,
    run: VolumeCommandRunner = run_on_volume,
    mega: MegaReachability | None = None,
) -> ServiceAnswer:
    """
    Return what the service *sync* talks to answers, as seen from its host.

    Without *credential_fn*, whether it would take the credential is left open. *mega*,
    shared by the checks of several syncs, asks MEGA once for all of them.
    """
    match sync:
        case CommandSyncConfig():
            return command_availability.check_command(
                sync,
                config,
                resolved_endpoints,
                run=run,
            )
        case GitSyncConfig():
            return mirror.check_service(sync, config, resolved_endpoints, run=run)
        case ForgeSyncConfig():
            return forge.check_service(
                sync,
                config,
                resolved_endpoints,
                credential_fn=credential_fn,
                run=run,
            )
        case ResticSyncConfig() | BorgSyncConfig():
            remote = rclone_check.check_repository_remote(
                sync,
                config,
                resolved_endpoints,
                credential_fn=credential_fn,
                run=run,
            )
            if remote.state is not ServiceState.READY:
                return remote
            if isinstance(sync, BorgSyncConfig):
                return borg.check_service(
                    sync,
                    config,
                    resolved_endpoints,
                    credential_fn=credential_fn,
                    run=run,
                )
            return restic.check_service(
                sync,
                config,
                resolved_endpoints,
                credential_fn=credential_fn,
                run=run,
            )
        case RcloneSyncConfig():
            return rclone_check.check_service(
                sync,
                config,
                resolved_endpoints,
                credential_fn=credential_fn,
                run=run,
                mega=mega,
            )
        case DatabaseSyncConfig():
            return database.check_service(
                sync,
                config,
                resolved_endpoints,
                credential_fn=credential_fn,
                run=run,
            )
        case RsyncSyncConfig() | InPlaceSnapshotSyncConfig():
            return SERVICE_READY
