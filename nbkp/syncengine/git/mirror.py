"""The mirrors of a git sync: from its config to the repositories to mirror."""

import subprocess
from collections.abc import Callable

from pydantic import SecretStr

from nbkp.config import Config, GitSyncConfig
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.git.repositories import (
    Repository,
    SignIn,
    SourceDirectory,
    a_server_answers,
    mirror_repositories,
)
from nbkp.syncengine.host import host_suffix, host_volume
from nbkp.syncengine.paths import resolve_destination_path, resolve_source_path
from nbkp.syncengine.process import ProcessRunner, run_local_process
from nbkp.syncengine.service import ServiceAnswer


def _source_path(sync: GitSyncConfig, config: Config) -> str | None:
    source = config.source_endpoint(sync)
    return (
        resolve_source_path(config.volumes[source.volume], source)
        if source is not None
        else None
    )


def _repositories(sync: GitSyncConfig) -> list[Repository]:
    return [
        Repository(url=url, mirror_path=parsed.mirror_path)
        for url, parsed in zip(sync.repositories, sync.urls, strict=True)
    ]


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
    host = host_suffix(sync, config, resolved_endpoints)
    destination = resolve_destination_path(sync.destination, config, dest_suffix)
    source = _source_path(sync, config)
    but = f", except {', '.join(sync.exclude)}," if sync.exclude else ""
    return (
        (f"mirror the git repositories below {source}{but} into {destination}{host}",)
        if source is not None
        else tuple(
            f"mirror {repository.url} into {destination}/{repository.mirror_path}{host}"
            for repository in _repositories(sync)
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

    See :func:`~nbkp.syncengine.git.repositories.mirror_repositories`. *dest_suffix* and
    *link_dest* are where a snapshot mode has it write, and the previous snapshot
    relative to that, as for rsync.

    Raises the :class:`~nbkp.credentials.CredentialError` of a credential that cannot
    be retrieved, before anything runs.
    """
    # A preview signs in to nothing.
    credential_id = None if dry_run else sync.credential_id
    source = _source_path(sync, config)
    return mirror_repositories(
        SourceDirectory(source, sync.exclude)
        if source is not None
        else _repositories(sync),
        host_volume(sync, config),
        resolve_destination_path(sync.destination, config, dest_suffix),
        dry_run=dry_run,
        link_dest=link_dest,
        sign_in=(
            SignIn(
                server=sync.urls[0].origin,
                username=sync.username,
                password=SecretStr(credential_fn(credential_id)),
            )
            if credential_id is not None
            else None
        ),
        on_output=on_output,
        resolved_endpoints=resolved_endpoints,
        run_process=run_process,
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


def check_service(
    sync: GitSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> ServiceAnswer:
    """
    Return whether a git server of *sync* answers, as seen from its host.

    One is enough: with a server down among others that answer, the sync runs, mirrors
    what it can and fails. Skipping it would leave every repository without a backup,
    and say nothing.
    """
    urls = server_urls(sync)
    return ServiceAnswer.reachable(
        answers=not urls
        or a_server_answers(
            urls,
            host_volume(sync, config),
            resolved_endpoints,
            run=run,
        ),
    )
