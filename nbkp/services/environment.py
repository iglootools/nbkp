"""
The environment variables that give a service's own tool the setup nbkp has for it.

docs/internals.md, "Using a Service by Hand".
"""

import csv
import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from nbkp.config import (
    BorgService,
    Config,
    CredentialId,
    DatabaseService,
    ForgejoService,
    ForgeService,
    GithubService,
    GitlabService,
    RcloneService,
    RemoteVolume,
    RepositoryService,
    ResticService,
    Service,
    ServiceSlug,
    SshEndpointSlug,
)
from nbkp.credentials import CredentialFn

SERVICE_VARIABLES = "NBKP_SERVICE_VARIABLES"
"""The variable that names those nbkp set in a terminal, to unset these and no other."""

_VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class Secret:
    """A variable whose value is a secret, for a tool that can only take it so."""

    credential_id: CredentialId


@dataclass(frozen=True)
class SecretCommand:
    """A variable whose value is the command that prints a secret, as rclone runs it."""

    credential_id: CredentialId


type Variables = Mapping[str, str | Secret | SecretCommand]
"""The variables to set, by name."""


def build_variables(
    service: Service,
    home: Path,
    *,
    repository: str | None = None,
) -> Variables:
    """
    Return the variables that give the tool of *service* what nbkp knows of it.

    *repository* is where its repository is, for one without an address in the config
    (:func:`find_repository`).
    """
    variables = _variables_of(service, home, repository)
    return {name: value for name, value in variables.items() if value is not None}


def _variables_of(
    service: Service,
    home: Path,
    repository: str | None,
) -> Mapping[str, str | Secret | SecretCommand | None]:
    """Return the variables of *service*, ``None`` for what the config leaves out."""
    credential_id = service.credential_id
    secret = Secret(credential_id) if credential_id is not None else None
    match service:
        case RcloneService(config_file=config_file):
            return {
                # rclone takes a tilde there for the name of a directory.
                "RCLONE_CONFIG": (
                    _expand_home(config_file, home) if config_file is not None else None
                ),
                "RCLONE_PASSWORD_COMMAND": (
                    SecretCommand(credential_id) if credential_id is not None else None
                ),
            }
        case BorgService():
            return {
                "BORG_REPO": service.repository or repository,
                **{
                    name: Secret(variable_id)
                    for name, variable_id in service.secret_variables.items()
                },
            }
        case ResticService():
            return {
                "RESTIC_REPOSITORY": service.repository or repository,
                **{
                    name: Secret(variable_id)
                    for name, variable_id in service.secret_variables.items()
                },
            }
        case GithubService():
            token_variable, *_ = service.secret_fallback.variables
            return {
                "GH_HOST": (urlsplit(service.url).hostname or "").lower(),
                # Without one, gh has its own way to sign in, which nbkp uses too.
                token_variable: secret,
            }
        case GitlabService():
            return {
                # With the port, if any: glab takes it there, unlike gh.
                "GITLAB_HOST": urlsplit(service.url).netloc.lower(),
                "GITLAB_TOKEN": secret,
            }
        case ForgejoService():
            # Those of tea, Gitea's tool, which needs both to use them.
            return {"GITEA_INSTANCE_URL": service.url, "GITEA_TOKEN": secret}
        case DatabaseService(type="postgresql"):
            return {
                "PGHOST": service.host,
                "PGPORT": str(service.port) if service.port is not None else None,
                "PGUSER": service.user,
                "PGPASSWORD": secret,
            }
        case DatabaseService():
            # MYSQL_HOST is left out: the client reads it but not the dump tool, which
            # would then use another server. nbkp gives the options for both instead.
            return {"MYSQL_PWD": secret}


def _expand_home(path: str, home: Path) -> str:
    return str(home / path.removeprefix("~/")) if path.startswith("~/") else path


def credential_ids_in(variables: Variables) -> tuple[CredentialId, ...]:
    """Return the ids of the secrets that *variables* need."""
    return tuple(
        value.credential_id
        for value in variables.values()
        if isinstance(value, Secret | SecretCommand)
    )


def resolve_variables(
    variables: Variables,
    credential_fn: CredentialFn,
    get_secret_command: Sequence[str],
) -> dict[str, str]:
    """
    Return *variables* as a command gets them, the secrets included.

    *get_secret_command* prints the secret whose id is added to it. Raises the
    :class:`~nbkp.credentials.CredentialError` of a secret that cannot be retrieved.
    """

    def resolve(value: str | Secret | SecretCommand) -> str:
        match value:
            case str():
                return value
            case Secret(credential_id=credential_id):
                return credential_fn(credential_id).get_secret_value()
            case SecretCommand(credential_id=credential_id):
                return format_rclone_command([*get_secret_command, credential_id])

    return {name: resolve(value) for name, value in variables.items()}


def format_rclone_command(command: Sequence[str]) -> str:
    """
    Return *command* as rclone splits it: fields of CSV, with spaces between them.

    No shell reads it, so a shell's quotes would be part of the arguments.
    """
    line = io.StringIO()
    csv.writer(line, delimiter=" ", lineterminator="").writerow(command)
    return line.getvalue()


def previous_variables(environ: Mapping[str, str]) -> tuple[str, ...]:
    """
    Return the variables that nbkp set in the terminal of *environ*.

    What is no name of a variable is left out, as a shell evaluates the result.
    """
    names = environ.get(SERVICE_VARIABLES, "").split(",")
    return tuple(name for name in names if _VARIABLE_NAME.fullmatch(name))


def without_previous(environ: Mapping[str, str]) -> dict[str, str]:
    """Return *environ* as it is without what nbkp set in it for another service."""
    left_out = {SERVICE_VARIABLES, *previous_variables(environ)}
    return {name: value for name, value in environ.items() if name not in left_out}


def find_repository(config: Config, slug: ServiceSlug) -> str | None:
    """
    Return where the repository of a service is, if it has one and that is known.

    It is not for one on a volume that gets its path when it is mounted.
    """
    service = config.services[slug]
    if not isinstance(service, RepositoryService):
        return None
    try:
        return config.repository_address(service)
    except ValueError:
        return None


def find_only_host(config: Config, slug: ServiceSlug) -> SshEndpointSlug | None:
    """
    Return the remote host that the setup of a service is for, ``None`` for this one.

    rclone's configuration file is on the host that runs the sync, unless nbkp sends it
    from here. A repository can be a path there, or need that rclone, and the
    address of a database is as seen from there. With a sync on this machine too, or
    none at all, they are taken to be right here.
    """
    match config.services[slug]:
        case (
            ForgeService()
            | RcloneService(send_config_file=True)
            | RepositoryService(is_on_host=False)
        ):
            return None
    hosts = [
        volume.ssh_endpoint if isinstance(volume, RemoteVolume) else None
        for sync in config.syncs.values()
        if slug in sync.ends
        for volume in [config.volumes[config.endpoints_of(sync)[0].volume]]
    ]
    return hosts[0] if hosts and None not in hosts else None
