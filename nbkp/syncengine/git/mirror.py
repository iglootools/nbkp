"""Mirroring repositories with ``git``, on the host of the volumes."""

import posixpath
import subprocess
from collections.abc import Callable

from pydantic import SecretStr

from nbkp.config import (
    Config,
    GitSyncConfig,
    RemoteVolume,
    SyncEndpoint,
    resolve_endpoint_path,
)
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.bounded import succeeds_in_time
from nbkp.syncengine.host import host_volume, run_on_host
from nbkp.syncengine.paths import resolve_source_path
from nbkp.syncengine.process import ProcessRunner, run_local_process
from nbkp.syncengine.script import script_command

_PACKAGE = "nbkp.syncengine.git"
_PASSWORD_VARIABLE = "NBKP_GIT_PASSWORD"  # noqa: S105 -- a variable's name


def _destination(sync: GitSyncConfig, config: Config) -> SyncEndpoint:
    return config.sync_endpoints[sync.destination]


def _source_path(sync: GitSyncConfig, config: Config) -> str | None:
    source = config.source_endpoint(sync)
    return (
        resolve_source_path(config.volumes[source.volume], source)
        if source is not None
        else None
    )


def _destination_path(
    sync: GitSyncConfig,
    config: Config,
    dest_suffix: str | None,
) -> str:
    destination = _destination(sync, config)
    base = resolve_endpoint_path(
        config.volumes[destination.volume],
        destination.subdir,
    )
    return posixpath.join(base, dest_suffix) if dest_suffix is not None else base


def describe_mirroring(
    sync: GitSyncConfig,
    config: Config,
    *,
    resolved_endpoints: ResolvedEndpoints,
    dest_suffix: str | None = None,
) -> tuple[str, ...]:
    """
    Return what a run mirrors, and where, in lines for a person.

    The command itself carries a whole script, and would tell nobody anything.
    """
    volume = host_volume(sync, config)
    host = (
        f" on {resolved_endpoints[volume.slug].server.host}"
        if isinstance(volume, RemoteVolume)
        else ""
    )
    destination = _destination_path(sync, config, dest_suffix)
    source = _source_path(sync, config)
    but = f", except {', '.join(sync.exclude)}," if sync.exclude else ""
    return (
        (f"mirror the git repositories below {source}{but} into {destination}{host}",)
        if source is not None
        else tuple(
            f"mirror {url} into {destination}/{parsed.mirror_path}{host}"
            for url, parsed in zip(sync.repositories, sync.urls, strict=True)
        )
    )


def mirror(
    sync: GitSyncConfig,
    config: Config,
    *,
    dry_run: bool = False,
    dest_suffix: str | None = None,
    link_dest: str | None = None,
    on_output: Callable[[str], None] | None = None,
    resolved_endpoints: ResolvedEndpoints,
    credential_fn: CredentialFn = no_credential_fn,
    run_process: ProcessRunner = run_local_process,
) -> subprocess.CompletedProcess[str]:
    """
    Mirror the repositories of *sync* into its destination.

    A repository that fails does not keep the others from being mirrored, and the
    result is then a non-zero exit. *dry_run* only says what would be mirrored.
    *dest_suffix* and *link_dest* are where a snapshot mode has it write, and the
    previous snapshot relative to that, as for rsync.

    Raises the :class:`~nbkp.credentials.CredentialError` of a credential that cannot
    be retrieved, before anything runs.
    """
    destination = _destination_path(sync, config, dest_suffix)
    # A preview signs in to nothing.
    credential_id = None if dry_run else sync.credential_id
    return run_on_host(
        script_command(
            _PACKAGE,
            "mirror.sh",
            "preview" if dry_run else "run",
            destination,
            posixpath.normpath(posixpath.join(destination, link_dest))
            if link_dest is not None
            else "",
            sync.urls[0].origin if credential_id is not None else "",
            sync.username,
            _source_path(sync, config) or "",
            *sync.exclude,
            *(
                arg
                for url, parsed in zip(sync.repositories, sync.urls, strict=True)
                for arg in (url, parsed.mirror_path)
            ),
        ),
        host_volume(sync, config),
        on_output=on_output,
        resolved_endpoints=resolved_endpoints,
        secrets=(
            {_PASSWORD_VARIABLE: SecretStr(credential_fn(credential_id))}
            if credential_id is not None
            else {}
        ),
        run_process=run_process,
    )


# As mirror.sh words it, in lines of their own.
_KEPT_PREFIX = "kept "
_KEPT_SUFFIX = ", which the sync no longer mirrors"


def kept_mirrors(output: str) -> tuple[str, ...]:
    """Return the mirrors that the *output* of :func:`mirror` says it only kept."""
    return tuple(
        line.removeprefix(_KEPT_PREFIX).removesuffix(_KEPT_SUFFIX)
        for line in output.splitlines()
        if line.startswith(_KEPT_PREFIX) and line.endswith(_KEPT_SUFFIX)
    )


def required_programs(sync: GitSyncConfig) -> tuple[str, ...]:
    """Return the programs mirroring needs: git, and ssh for a URL that uses it."""
    uses_ssh = any(url.scheme == "ssh" for url in sync.urls)
    return ("git", "ssh") if uses_ssh else ("git",)


def server_urls(sync: GitSyncConfig) -> tuple[str, ...]:
    """Return the first repository of each server; none for one on the host itself."""
    first = {
        parsed.origin: url
        for url, parsed in reversed(
            [*zip(sync.repositories, sync.urls, strict=True)],
        )
        if parsed.scheme != "file"
    }
    return tuple(reversed(first.values()))


def is_available(
    sync: GitSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """
    Return whether a git server of *sync* answers, as seen from its host.

    One is enough: with a server down among others that answer, the sync runs, mirrors
    what it can and fails. Skipping it would leave every repository without a backup,
    and say nothing.
    """
    urls = server_urls(sync)
    return not urls or succeeds_in_time(
        script_command(_PACKAGE, "reachable.sh", *urls),
        host_volume(sync, config),
        resolved_endpoints,
        run=run,
    )
