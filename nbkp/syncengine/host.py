"""Running the command of an engine on the host that holds a sync's endpoints."""

import subprocess
from collections.abc import Callable

from nbkp.config import BaseSyncConfig, Config, HostSyncConfig, RemoteVolume, Volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.ssh import build_ssh_base_args, shell_join
from nbkp.syncengine.process import (
    NO_FILES,
    NO_SECRETS,
    ProcessRunner,
    Secrets,
    SentFiles,
    StopMethod,
    run_local_process,
    stoppable_remote_command,
)


def host_volume(sync: BaseSyncConfig, config: Config) -> Volume:
    """
    Return a volume on the host that runs the engine of *sync*.

    Either one does: config validation puts both endpoints on one host.
    """
    return config.volumes[config.endpoints_of(sync)[0].volume]


def host_suffix(
    sync: HostSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
) -> str:
    """Return `` on <host>`` for a sync that runs on a remote one, else nothing."""
    match host_volume(sync, config):
        case RemoteVolume(slug=slug):
            return f" on {resolved_endpoints[slug].server.host}"
        case _:
            return ""


def host_command(
    cmd: list[str],
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    stoppable: bool = False,
) -> list[str]:
    """
    Return the argument list that runs *cmd* on the host of *volume*, from here.

    An ``ssh`` for a remote volume. *stoppable* makes the remote command end with its
    standard input, which the caller must keep open; a preview leaves it out.

    Raises :class:`KeyError` when a remote volume is missing from *resolved_endpoints*.
    """
    match volume:
        case RemoteVolume():
            endpoint = resolved_endpoints[volume.slug]
            return [
                *build_ssh_base_args(endpoint.server, endpoint.proxy_chain),
                stoppable_remote_command(cmd) if stoppable else shell_join(cmd),
            ]
        case _:
            return cmd


def run_on_host(
    cmd: list[str],
    volume: Volume,
    *,
    on_output: Callable[[str], None] | None = None,
    resolved_endpoints: ResolvedEndpoints,
    secrets: Secrets = NO_SECRETS,
    files: SentFiles = NO_FILES,
    run_process: ProcessRunner = run_local_process,
) -> subprocess.CompletedProcess[str]:
    """
    Run *cmd* on the host of *volume*, in a way that lets nbkp stop it.

    *files* are for a remote host only: this one has them already. *run_process* starts
    the built command: :func:`run_local_process` by default, a fake in tests.
    """
    return run_process(
        host_command(cmd, volume, resolved_endpoints, stoppable=True),
        on_output,
        stop=(
            StopMethod.END_OF_INPUT
            if isinstance(volume, RemoteVolume)
            else StopMethod.SIGNAL
        ),
        secrets=secrets,
        files=files,
    )
