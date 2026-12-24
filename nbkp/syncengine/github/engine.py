"""Mirroring the repositories of GitHub accounts."""

import subprocess
from collections.abc import Callable
from fnmatch import fnmatchcase
from importlib.util import find_spec
from urllib.parse import urlsplit

from pydantic import SecretStr

from nbkp.config import Config, GithubService, GithubSyncConfig, RemoteVolume
from nbkp.credentials import CredentialFn, no_credential_fn
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncengine.git.repositories import (
    Repository,
    SignIn,
    a_server_answers,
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


class GithubListingError(Exception):
    """The repositories to mirror could not be listed."""

    def __init__(self, reason: str = "no repository to mirror was found") -> None:
        """Build the error from why, by default that the list is empty."""
        super().__init__(reason)


def has_client() -> bool:
    """Return whether PyGithub is installed."""
    return find_spec("github") is not None


def _service(sync: GithubSyncConfig, config: Config) -> GithubService:
    return config.services[sync.service]


def _token(service: GithubService, credential_fn: CredentialFn | None) -> str | None:
    return (
        credential_fn(service.credential_id)
        if service.credential_id is not None and credential_fn is not None
        else None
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
    token = _token(service, credential_fn)
    try:
        listed = list_repositories(service.url, token, sync.owners)
    except GithubApiError as e:
        raise GithubListingError(e.detail) from e
    host = urlsplit(service.url).hostname or ""
    repositories = [
        Repository(
            url=f"{service.url}/{repository.full_name}.git",
            mirror_path=f"{host}/{repository.full_name}.git",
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
            if token is not None and not dry_run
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
    run: VolumeCommandRunner = run_on_volume,
) -> ServiceAnswer:
    """
    Return whether GitHub answers, here and on the volumes' host, and takes the token.

    Without *credential_fn*, only whether it answers.
    """
    if not has_client():
        return ServiceAnswer(ServiceState.EXTRA_MISSING)
    service = _service(sync, config)
    try:
        check_access(service.url, _token(service, credential_fn))
    except GithubApiError as e:
        return ServiceAnswer(e.state, e.detail)
    volume = host_volume(sync, config)
    return ServiceAnswer.reachable(
        # A host may be cut off from what this machine reaches.
        answers=not isinstance(volume, RemoteVolume)
        or a_server_answers(
            [f"{service.url}/nbkp/reachable"],
            volume,
            resolved_endpoints,
            run=run,
        ),
    )
