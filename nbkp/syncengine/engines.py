"""What nbkp asks of an engine before a run, whichever engine it is."""

from collections.abc import Mapping

from nbkp.config import (
    BaseSyncConfig,
    CommandSyncConfig,
    Config,
    DatabaseSyncConfig,
    GithubSyncConfig,
    GitSyncConfig,
    InPlaceSnapshotSyncConfig,
    RcloneSyncConfig,
    RsyncSyncConfig,
    SyncConfig,
)
from nbkp.credentials import CredentialFn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.command import availability as command_availability, command
from nbkp.syncengine.database import engine as database
from nbkp.syncengine.git import mirror
from nbkp.syncengine.git.repositories import MINIMUM_GIT_VERSION
from nbkp.syncengine.github import engine as github
from nbkp.syncengine.rclone import engine as rclone
from nbkp.syncengine.rclone.mega import MegaReachability
from nbkp.syncengine.service import SERVICE_READY, ServiceAnswer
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
        case GithubSyncConfig():
            return github.required_programs(sync)
        case RcloneSyncConfig():
            return (rclone.PROGRAM,)
        case DatabaseSyncConfig():
            return database.required_programs(sync, config)
        case RsyncSyncConfig():
            return ()
        case InPlaceSnapshotSyncConfig():
            # What its engine runs is a need of the endpoint that has the snapshots.
            return ("find", "mount")


def minimum_versions(sync: SyncConfig) -> Mapping[str, Version]:
    """
    Return the oldest version that can run *sync*, of the programs where it matters.

    None for rsync, as above, nor for a command, whose needs only its author knows. The
    dump tools have to be as recent as the server, which ``check.sh`` compares.
    """
    match sync:
        case GitSyncConfig() | GithubSyncConfig():
            return {"git": MINIMUM_GIT_VERSION}
        case RcloneSyncConfig():
            return {rclone.PROGRAM: rclone.MINIMUM_VERSION}
        case (
            CommandSyncConfig()
            | DatabaseSyncConfig()
            | RsyncSyncConfig()
            | InPlaceSnapshotSyncConfig()
        ):
            return dict[str, Version]()


def required_extra(sync: BaseSyncConfig) -> str | None:
    """Return the optional extra nbkp must be installed with to run *sync*, if any."""
    return github.EXTRA if isinstance(sync, GithubSyncConfig) else None


def has_service_check(sync: SyncConfig) -> bool:
    """Return whether :func:`check_service` has anything to run for *sync*."""
    match sync:
        case CommandSyncConfig():
            return bool(sync.available_when)
        case GitSyncConfig():
            return bool(mirror.server_urls(sync))
        case GithubSyncConfig() | RcloneSyncConfig():
            return True
        case DatabaseSyncConfig():
            return sync.service is not None
        case RsyncSyncConfig() | InPlaceSnapshotSyncConfig():
            return False


def check_needs_credentials(sync: SyncConfig) -> bool:
    """Return whether :func:`check_service` signs in as *sync* does."""
    return isinstance(sync, RcloneSyncConfig | GithubSyncConfig | DatabaseSyncConfig)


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
            return ServiceAnswer.reachable(
                answers=command_availability.is_available(
                    sync,
                    config,
                    resolved_endpoints,
                    run=run,
                ),
            )
        case GitSyncConfig():
            return mirror.check_service(sync, config, resolved_endpoints, run=run)
        case GithubSyncConfig():
            return github.check_service(
                sync,
                config,
                resolved_endpoints,
                credential_fn=credential_fn,
                run=run,
            )
        case RcloneSyncConfig():
            return rclone.check_service(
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
