"""What the engines that back up to an encrypted repository have in common."""

import posixpath
import re
from collections.abc import Callable

from nbkp.config import (
    Config,
    RepositoryService,
    RepositorySyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
)
from nbkp.credentials import CredentialFn
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import ssh_connection_errors
from nbkp.syncengine.host import host_volume
from nbkp.syncengine.paths import resolve_source_path
from nbkp.syncengine.script import script_command
from nbkp.syncengine.service import (
    SERVICE_READY,
    ServiceAnswer,
    ServiceState,
)

_REPOSITORY_ID = re.compile(r'"id":\s*"([0-9a-f]{64})"')


def through_rclone(address: str | None) -> bool:
    """Return whether the tool of a repository starts rclone to reach *address*."""
    return address is not None and address.startswith("rclone:")


def endpoint_of(sync: RepositorySyncConfig, config: Config) -> SyncEndpoint:
    """Return the sync endpoint that *sync* backs up, or restores."""
    [slug] = (end for end in sync.ends if end not in config.services)
    return config.sync_endpoints[SyncEndpointSlug(slug)]


def backed_up_directory(sync: RepositorySyncConfig, config: Config) -> str:
    """Return the path of what *sync* backs up, on its host."""
    source = endpoint_of(sync, config)
    directory = resolve_source_path(config.volumes[source.volume], source)
    return (
        directory
        if sync.source_subdir is None
        else posixpath.join(directory, sync.source_subdir)
    )


def is_whole_volume(sync: RepositorySyncConfig, config: Config) -> bool:
    """Return whether *sync* copies a volume from its root, where system files are."""
    return sync.source_subdir is None and endpoint_of(sync, config).subdir is None


def reads_snapshot(sync: RepositorySyncConfig, config: Config) -> bool:
    """Return whether what *sync* reads is another directory at each run."""
    return endpoint_of(sync, config).snapshot_mode != "none"


def ask_repository(
    sync: RepositorySyncConfig,
    service: RepositoryService,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    package: str,
    args: tuple[str, ...],
    credential_fn: CredentialFn | None,
    run: VolumeCommandRunner,
    classify: Callable[[int, str], ServiceAnswer],
) -> ServiceAnswer:
    """
    Return whether the repository of *sync* opens, and its id.

    ``check.sh`` of *package* asks, on the host of *sync*. It gets *args*, then the name
    of each secret, whose values it reads from its standard input. It prints the id of
    the repository as JSON, and *classify* makes an answer of its exit code and of what
    it says on standard error.

    Without *credential_fn* nothing can be asked, and the service passes for ready.
    """
    if credential_fn is None:
        return SERVICE_READY
    secrets = {
        name: credential_fn(credential_id).get_secret_value()
        for name, credential_id in service.secret_variables.items()
    }
    try:
        result = run(
            script_command(package, "check.sh", *args, *secrets),
            host_volume(sync, config),
            resolved_endpoints,
            stdin="".join(f"{value}\n" for value in secrets.values()),
            idempotent=True,
        )
    except ssh_connection_errors():
        return ServiceAnswer(ServiceState.NO_ANSWER)
    answer = classify(result.returncode, result.stderr)
    return (
        identify_repository(result.stdout)
        if answer.state is ServiceState.READY
        else answer
    )


def identify_repository(repository_config: str) -> ServiceAnswer:
    """Return the id that *repository_config* has, the JSON of the repository's tool."""
    match _REPOSITORY_ID.search(repository_config):
        case None:
            return ServiceAnswer(ServiceState.REFUSED)
        case found:
            return ServiceAnswer(repository_id=found[1])
