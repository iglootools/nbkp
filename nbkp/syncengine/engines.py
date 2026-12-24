"""What nbkp asks of an engine before a run, whichever engine it is."""

from nbkp.config import (
    BaseSyncConfig,
    CommandSyncConfig,
    Config,
    DatabaseSyncConfig,
    GithubSyncConfig,
    GitSyncConfig,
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
from nbkp.syncengine.github import engine as github
from nbkp.syncengine.rclone import engine as rclone
from nbkp.syncengine.service import SERVICE_READY, ServiceAnswer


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
        case RsyncSyncConfig():
            return False


def check_service(
    sync: SyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    credential_fn: CredentialFn | None = None,
    run: VolumeCommandRunner = run_on_volume,
) -> ServiceAnswer:
    """
    Return what the service *sync* talks to answers, as seen from its host.

    Without *credential_fn*, whether it would take the credential is left open.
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
            )
        case DatabaseSyncConfig():
            return database.check_service(
                sync,
                config,
                resolved_endpoints,
                credential_fn=credential_fn,
                run=run,
            )
        case RsyncSyncConfig():
            return SERVICE_READY
