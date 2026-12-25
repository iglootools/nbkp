"""Mirroring the repositories of GitHub accounts."""

import os
import subprocess
from collections.abc import Callable, Mapping
from fnmatch import fnmatchcase
from importlib.util import find_spec
from urllib.parse import urlencode, urlsplit

from pydantic import SecretStr

from nbkp.config import Config, GithubService, GithubSyncConfig, RemoteVolume
from nbkp.credentials import (
    CommandFn,
    CredentialFn,
    find_fallback,
    no_credential_fn,
    run_captured,
)
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.git.repositories import (
    Repository,
    SignIn,
    a_server_answers,
    check_ssh_sign_in,
    mirror_repositories,
)
from nbkp.syncengine.host import host_suffix, host_volume
from nbkp.syncengine.paths import resolve_destination_path
from nbkp.syncengine.process import ProcessRunner, run_local_process
from nbkp.syncengine.service import ServiceAnswer, ServiceState
lazy from nbkp.syncengine.github.api import (
    GithubApiError,
    GithubRepository,
    check_access,
    list_repositories,
)

EXTRA = "github"
"""The optional extra of nbkp's that has PyGithub."""

# What GitHub documents for a token. It accepts any name.
_USERNAME = "x-access-token"

# One to ask for when what matters is who answers. It need not exist.
_ANY_REPOSITORY = "nbkp/reachable"


class GithubListingError(Exception):
    """The repositories to mirror could not be listed."""

    def __init__(self, reason: str = "no repository to mirror was found") -> None:
        """Build the error from why, by default that the list is empty."""
        super().__init__(reason)


def has_client() -> bool:
    """Return whether PyGithub is installed."""
    return find_spec("github") is not None


def _service(sync: GithubSyncConfig, config: Config) -> GithubService:
    return config.service_of(sync, GithubService)


def find_token(
    sync: GithubSyncConfig,
    config: Config,
    credential_fn: CredentialFn | None,
    environ: Mapping[str, str],
    run_command: CommandFn,
) -> str | None:
    """
    Return the token to sign in with, ``None`` to see public repositories only.

    A service without a ``credential-id`` gets the one `gh` would use. The config says
    nothing about that token, so a remote host only gets it with ``allow-remote``.
    """
    service = _service(sync, config)
    if service.credential_id is not None:
        return credential_fn(service.credential_id) if credential_fn else None
    stays_here = sync.protocol == "ssh" or not isinstance(
        host_volume(sync, config),
        RemoteVolume,
    )
    if not (stays_here or sync.allow_remote):
        return None
    found = find_fallback(service.secret_fallback, environ, run_command)
    return found.secret.get_secret_value() if found is not None else None


def required_programs(sync: GithubSyncConfig) -> tuple[str, ...]:
    """Return the programs the host of *sync* needs."""
    return ("git", "ssh") if sync.protocol == "ssh" else ("git",)


def ssh_address(service: GithubService) -> str:
    """Return who to sign in as over SSH, and where: ``git@<host>``."""
    return f"git@{_host(service)}"


def new_token_url(sync: GithubSyncConfig, config: Config) -> str:
    """Return the page that creates a token with no more than what *sync* needs."""
    permissions = {
        "metadata": "read",
        # What git needs the token for, when it is not to list the repositories only.
        **({"contents": "read"} if sync.protocol == "https" else {}),
    }
    query = urlencode({"name": "nbkp", **permissions})
    return f"{_service(sync, config).url}/settings/personal-access-tokens/new?{query}"


def _host(service: GithubService) -> str:
    return urlsplit(service.url).hostname or ""


def _repository_url(
    full_name: str,
    sync: GithubSyncConfig,
    service: GithubService,
) -> str:
    return (
        f"{ssh_address(service)}:{full_name}.git"
        if sync.protocol == "ssh"
        else f"{service.url}/{full_name}.git"
    )


def _mirror_path(
    full_name: str,
    sync: GithubSyncConfig,
    service: GithubService,
) -> str:
    return (
        f"{full_name.partition('/')[2]}.git"
        if sync.layout == "flat"
        else f"{_host(service)}/{full_name}.git"
    )


def describe_mirroring(
    sync: GithubSyncConfig,
    config: Config,
    *,
    resolved_endpoints: ResolvedEndpoints,
    dest_suffix: str | None = None,
) -> tuple[str, ...]:
    """Return what a run mirrors, and where, in a line for a person."""
    owners = ", ".join(sync.owners) or "the token's account"
    url = _service(sync, config).url
    destination = resolve_destination_path(sync.destination, config, dest_suffix)
    host = host_suffix(sync, config, resolved_endpoints)
    return (f"mirror the repositories of {owners} on {url} into {destination}{host}",)


def _is_wanted(repository: GithubRepository, sync: GithubSyncConfig) -> bool:
    full_name = repository.full_name.lower()
    names = (full_name, full_name.partition("/")[2])
    return (sync.forks or not repository.fork) and not any(
        fnmatchcase(name, pattern.lower()) for pattern in sync.exclude for name in names
    )


def mirror_accounts(
    sync: GithubSyncConfig,
    config: Config,
    *,
    dry_run: bool = False,
    dest_suffix: str | None = None,
    link_dest: str | None = None,
    on_output: Callable[[str], None] | None = None,
    resolved_endpoints: ResolvedEndpoints,
    credential_fn: CredentialFn = no_credential_fn,
    environ: Mapping[str, str] = os.environ,
    run_command: CommandFn = run_captured,
    run_process: ProcessRunner = run_local_process,
) -> subprocess.CompletedProcess[str]:
    """
    List the repositories of *sync* from here, and mirror them on its volumes' host.

    The rest is as for :func:`~nbkp.syncengine.git.mirror.mirror`. A dry run lists them
    too, since only reading is involved.

    Raises :class:`GithubListingError` when there is no list, or nothing on it, and the
    :class:`~nbkp.credentials.CredentialError` of a token that cannot be retrieved.
    """
    service = _service(sync, config)
    token = find_token(sync, config, credential_fn, environ, run_command)
    try:
        listed = list_repositories(service.url, token, sync.owners)
    except GithubApiError as e:
        raise GithubListingError(e.detail) from e
    repositories = [
        Repository(
            url=_repository_url(repository.full_name, sync, service),
            mirror_path=_mirror_path(repository.full_name, sync, service),
        )
        for repository in listed
        if _is_wanted(repository, sync)
    ]
    if not repositories:
        # Success here would hide a wrong owner, or a token that lost its access.
        raise GithubListingError
    return mirror_repositories(
        repositories,
        host_volume(sync, config),
        resolve_destination_path(sync.destination, config, dest_suffix),
        dry_run=dry_run,
        link_dest=link_dest,
        sign_in=(
            SignIn(server=service.url, username=_USERNAME, password=SecretStr(token))
            # A preview signs in to nothing.
            if token is not None and not dry_run and sync.protocol == "https"
            else None
        ),
        on_output=on_output,
        resolved_endpoints=resolved_endpoints,
        run_process=run_process,
    )


def check_service(
    sync: GithubSyncConfig,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    credential_fn: CredentialFn | None,
    environ: Mapping[str, str] = os.environ,
    run_command: CommandFn = run_captured,
    run: VolumeCommandRunner = run_on_volume,
) -> ServiceAnswer:
    """
    Return whether GitHub answers, here and on the volumes' host, and lets nbkp in.

    That is with the token here, unless there is no *credential_fn* to get it, and over
    SSH, with the key of that host.
    """
    if not has_client():
        return ServiceAnswer(ServiceState.EXTRA_MISSING)
    service = _service(sync, config)
    try:
        check_access(
            service.url,
            find_token(sync, config, credential_fn, environ, run_command),
        )
    except GithubApiError as e:
        return ServiceAnswer(e.state, e.detail)
    volume = host_volume(sync, config)
    if sync.protocol == "ssh":
        return check_ssh_sign_in(
            _repository_url(_ANY_REPOSITORY, sync, service),
            volume,
            resolved_endpoints,
            run=run,
        )
    return ServiceAnswer.reachable(
        # A host may be cut off from what this machine reaches.
        answers=not isinstance(volume, RemoteVolume)
        or a_server_answers(
            [_repository_url(_ANY_REPOSITORY, sync, service)],
            volume,
            resolved_endpoints,
            run=run,
        ),
    )
