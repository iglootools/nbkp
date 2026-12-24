"""What nbkp asks of an engine before a run, whichever engine it is."""

from nbkp.config import (
    CommandSyncConfig,
    Config,
    GitSyncConfig,
    RsyncSyncConfig,
    SyncConfig,
)
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.command import availability as command_availability, command
from nbkp.syncengine.git import mirror


def required_programs(sync: SyncConfig) -> tuple[str, ...]:
    """
    Return the programs *sync* needs on its host, each once.

    None for rsync, which preflight checks apart: its version matters too.
    """
    match sync:
        case CommandSyncConfig():
            return command.required_programs(sync)
        case GitSyncConfig():
            return mirror.required_programs(sync)
        case RsyncSyncConfig():
            return ()


def has_availability_check(sync: SyncConfig) -> bool:
    """Return whether :func:`is_available` has anything to run for *sync*."""
    match sync:
        case CommandSyncConfig():
            return bool(sync.available_when)
        case GitSyncConfig():
            return bool(mirror.server_urls(sync))
        case RsyncSyncConfig():
            return False


def is_available(
    sync: SyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """Return whether what *sync* talks to answers, as seen from its host."""
    match sync:
        case CommandSyncConfig():
            return command_availability.is_available(
                sync,
                config,
                resolved_endpoints,
                run=run,
            )
        case GitSyncConfig():
            return mirror.is_available(sync, config, resolved_endpoints, run=run)
        case RsyncSyncConfig():
            return True
