"""Building and running the command of a sync, local or over SSH."""

import re
import subprocess
from collections.abc import Callable

from pydantic import SecretStr

from nbkp.config import (
    DESTINATION_PLACEHOLDER,
    SOURCE_PLACEHOLDER,
    CommandSyncConfig,
    Config,
    RemoteVolume,
    Volume,
    resolve_endpoint_path,
)
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.fsprotocol import STAGING_DIR
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.ssh import build_ssh_base_args, shell_join
from nbkp.syncengine.paths import resolve_source_path
from nbkp.syncengine.process import (
    ProcessRunner,
    StopMethod,
    run_local_process,
    stoppable_remote_command,
)

_PLACEHOLDER = re.compile(
    "|".join(re.escape(p) for p in (SOURCE_PLACEHOLDER, DESTINATION_PLACEHOLDER)),
)


def _placeholder_paths(sync: CommandSyncConfig, config: Config) -> dict[str, str]:
    """
    Return the directory that replaces each placeholder.

    The source is read from ``latest/`` when it has snapshots, and the destination
    written in ``staging/`` when btrfs snapshots are taken of it, as rsync does.
    """
    source = config.source_endpoint(sync)
    destination = config.destination_endpoint(sync)
    return {
        **(
            {
                SOURCE_PLACEHOLDER: resolve_source_path(
                    config.volumes[source.volume],
                    source,
                ),
            }
            if source is not None
            else {}
        ),
        **(
            {
                DESTINATION_PLACEHOLDER: "/".join(
                    [
                        resolve_endpoint_path(
                            config.volumes[destination.volume],
                            destination.subdir,
                        ),
                        *([STAGING_DIR] if destination.btrfs_snapshots.enabled else []),
                    ],
                ),
            }
            if destination is not None
            else {}
        ),
    }


def host_volume(sync: CommandSyncConfig, config: Config) -> Volume:
    """
    Return a volume on the host that runs the command.

    Either one does: config validation puts both endpoints on one host.
    """
    return config.volumes[config.endpoints_of(sync)[0].volume]


def fill_placeholders(
    args: list[str],
    sync: CommandSyncConfig,
    config: Config,
) -> list[str]:
    """Return *args* with the directories of *sync* in place of the placeholders."""
    paths = _placeholder_paths(sync, config)
    # In one pass, so that a path holding a placeholder's text is left alone.
    return [_PLACEHOLDER.sub(lambda match: paths[match[0]], arg) for arg in args]


def build_command(
    sync: CommandSyncConfig,
    config: Config,
    *,
    dry_run: bool = False,
    resolved_endpoints: ResolvedEndpoints,
    stoppable: bool = False,
) -> list[str]:
    """
    Return the argument list that runs the command of *sync*, on the orchestrator.

    An ``ssh`` when the endpoints are on a remote host. *dry_run* appends the sync's
    ``dry-run-args``. *stoppable* makes a remote command end with its standard input,
    which the caller must keep open; a preview leaves it out.

    Raises :class:`KeyError` when the remote volume is missing from
    *resolved_endpoints*.
    """
    cmd = fill_placeholders(
        [*sync.command, *(sync.dry_run_args if dry_run else [])],
        sync,
        config,
    )
    match host_volume(sync, config):
        case RemoteVolume() as volume:
            endpoint = resolved_endpoints[volume.slug]
            return [
                *build_ssh_base_args(endpoint.server, endpoint.proxy_chain),
                stoppable_remote_command(cmd) if stoppable else shell_join(cmd),
            ]
        case _:
            return cmd


def run_command(
    sync: CommandSyncConfig,
    config: Config,
    *,
    dry_run: bool = False,
    on_output: Callable[[str], None] | None = None,
    resolved_endpoints: ResolvedEndpoints,
    credential_fn: CredentialFn = no_credential_fn,
    run_process: ProcessRunner = run_local_process,
) -> subprocess.CompletedProcess[str]:
    """
    Run the command of *sync* on the host that holds its endpoints.

    *credential_fn* gives the secrets of its ``credentials``. Raises the
    :class:`~nbkp.credentials.CredentialError` of one that cannot be retrieved, before
    anything runs.

    *run_process* starts the built command: :func:`run_local_process` by default, a
    fake in tests.
    """
    return run_process(
        build_command(
            sync,
            config,
            dry_run=dry_run,
            resolved_endpoints=resolved_endpoints,
            stoppable=True,
        ),
        on_output,
        stop=(
            StopMethod.END_OF_INPUT
            if isinstance(host_volume(sync, config), RemoteVolume)
            else StopMethod.SIGNAL
        ),
        secrets={
            name: SecretStr(credential_fn(credential_id))
            for name, credential_id in sync.credentials.items()
        },
    )


def required_programs(sync: CommandSyncConfig) -> tuple[str, ...]:
    """Return the programs the command needs on its host, each once."""
    return tuple(
        dict.fromkeys(
            [sync.command[0], *sync.available_when[:1], *sync.requires],
        ),
    )
