"""Building and running the command of a sync, local or over SSH."""

import re
import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path

from nbkp.config import (
    DESTINATION_PLACEHOLDER,
    SOURCE_PLACEHOLDER,
    CommandSyncConfig,
    Config,
    RemoteVolume,
    resolve_endpoint_path,
)
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.fsprotocol import STAGING_DIR
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.configfile import check_config_file, read_config_file
from nbkp.syncengine.host import host_command, host_volume, run_on_host
from nbkp.syncengine.paths import resolve_source_path
from nbkp.syncengine.process import (
    NO_FILES,
    ProcessRunner,
    SentFiles,
    run_local_process,
)

_PLACEHOLDER = re.compile(
    "|".join(re.escape(p) for p in (SOURCE_PLACEHOLDER, DESTINATION_PLACEHOLDER)),
)


def _placeholder_paths(sync: CommandSyncConfig, config: Config) -> dict[str, str]:
    """
    Return the directory that replaces each placeholder.

    The source is read from ``latest/`` when it has snapshots, and the destination
    written in ``staging/`` when snapshots are taken of it, as rsync does.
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
                        *([STAGING_DIR] if destination.has_staging else []),
                    ],
                ),
            }
            if destination is not None
            else {}
        ),
    }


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
    resolved_endpoints: ResolvedEndpoints,
) -> list[str]:
    """
    Return the argument list that runs the command of *sync* from here, as shown.

    An ``ssh`` when the endpoints are on a remote host.

    Raises :class:`KeyError` when the remote volume is missing from
    *resolved_endpoints*.
    """
    return host_command(
        fill_placeholders(sync.command, sync, config),
        host_volume(sync, config),
        resolved_endpoints,
    )


def describe_command(
    sync: CommandSyncConfig,
    config: Config,
    *,
    resolved_endpoints: ResolvedEndpoints,
) -> tuple[str, ...]:
    """Return the command and its files, for a person; nothing when it has no file."""
    of = "a copy of " if _sends_files(sync, config) else ""
    return (
        (
            shlex.join(
                build_command(sync, config, resolved_endpoints=resolved_endpoints),
            ),
            *(
                f"with the path of {of}{path} in {name}"
                for name, path in sync.config_files.items()
            ),
        )
        if sync.config_files
        else ()
    )


def _sends_files(sync: CommandSyncConfig, config: Config) -> bool:
    return isinstance(host_volume(sync, config), RemoteVolume)


def check_config_files(sync: CommandSyncConfig, config: Config) -> None:
    """
    Check that the command can get each of its ``config-files``.

    Raises the :class:`~nbkp.syncengine.configfile.ConfigFileError` of the first that it
    cannot.
    """
    check = read_config_file if _sends_files(sync, config) else check_config_file
    for path in sync.config_files.values():
        check(path)


def _config_files(
    sync: CommandSyncConfig,
    config: Config,
) -> tuple[list[str], SentFiles]:
    """Return what gives the command its files: a prefix here, copies on a host."""
    if _sends_files(sync, config):
        return [], {
            name: read_config_file(path) for name, path in sync.config_files.items()
        }
    paths = {name: Path(path).expanduser() for name, path in sync.config_files.items()}
    return (
        ["env", *(f"{name}={path}" for name, path in paths.items())] if paths else []
    ), NO_FILES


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

    *dry_run* appends the sync's ``dry-run-args``. *credential_fn* gives the secrets of
    its ``credentials``. Raises the :class:`~nbkp.credentials.CredentialError` of one
    that cannot be retrieved, and the
    :class:`~nbkp.syncengine.configfile.ConfigFileError` of a file that cannot be sent,
    before anything runs.
    """
    prefix, files = _config_files(sync, config)
    args = [*sync.command, *(sync.dry_run_args if dry_run else [])]
    return run_on_host(
        [*prefix, *fill_placeholders(args, sync, config)],
        host_volume(sync, config),
        on_output=on_output,
        resolved_endpoints=resolved_endpoints,
        secrets={
            name: credential_fn(credential_id)
            for name, credential_id in sync.credentials.items()
        },
        files=files,
        run_process=run_process,
    )


def required_programs(sync: CommandSyncConfig) -> tuple[str, ...]:
    """Return the programs the command needs on its host, each once."""
    return tuple(
        dict.fromkeys(
            [sync.command[0], *sync.available_when[:1], *sync.requires],
        ),
    )
