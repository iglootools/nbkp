"""Whether a command sync can run: its files, then its ``available-when``."""

from nbkp.config import CommandSyncConfig, Config
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.bounded import succeeds_in_time
from nbkp.syncengine.command.command import check_config_files, fill_placeholders
from nbkp.syncengine.configfile import ConfigFileError
from nbkp.syncengine.host import host_volume
from nbkp.syncengine.service import ServiceAnswer


def check_command(
    sync: CommandSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> ServiceAnswer:
    """Return whether *sync* has its files, and what it talks to answers."""
    try:
        check_config_files(sync, config)
    except ConfigFileError as e:
        return e.answer
    return ServiceAnswer.reachable(
        answers=is_available(sync, config, resolved_endpoints, run=run),
    )


def is_available(
    sync: CommandSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """
    Run the ``available-when`` of *sync* on its host, and return whether it succeeded.

    A sync without one is available.
    """
    return not sync.available_when or succeeds_in_time(
        fill_placeholders(sync.available_when, sync, config),
        host_volume(sync, config),
        resolved_endpoints,
        run=run,
    )
