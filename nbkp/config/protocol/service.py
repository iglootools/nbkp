"""The config models of services: what holds data outside nbkp's volumes."""

import re
from dataclasses import dataclass
from typing import Annotated, Literal, Self, override
from urllib.parse import urlsplit

from pydantic import AfterValidator, Field, model_validator

from nbkp.config.protocol.base import ConfigModel
from nbkp.config.protocol.credentials import CredentialId, SecretVariables
from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.slugs import SLUG_RULE, ServiceSlug, SyncEndpointSlug


@dataclass(frozen=True)
class SecretFallback:
    """
    Where a service's own tool finds its secret.

    Used, in this order, when the ``credential-provider`` has none for the service.
    """

    variables: tuple[str, ...]
    """The environment variables the tool reads, first one first."""
    command: tuple[str, ...]
    """What prints the secret of the account the tool is signed in to."""
    sign_in: tuple[str, ...]
    """What signs the tool in, for a person to run."""


class BaseService(ConfigModel):
    """
    What every service has: something outside nbkp's volumes that holds data.

    Whether a sync reads it or writes to it is for the engines to say: each has its own
    ``routes``.
    """

    slug: Annotated[ServiceSlug, SLUG_RULE]
    credential_id: CredentialId | None = Field(
        default=None,
        min_length=1,
        description="Id that the service's secret has in the `credential-provider`",
    )

    @property
    def credential_ids(self) -> tuple[CredentialId, ...]:
        """Return the ids of all its secrets, each once."""
        return (self.credential_id,) if self.credential_id is not None else ()

    @property
    def secret_fallback(self) -> SecretFallback | None:
        """Return where else the secret may be, ``None`` for nowhere."""
        return None

    @property
    def server(self) -> str | None:
        """
        Return where its server is, for one that only its address tells from another.

        It never has a user name or a password.
        """
        return None


ForgeKind = Literal["github", "gitlab", "forgejo"]
"""The forges nbkp reads from, as the `type` of a service names them."""

# Without TLS, only on this computer: elsewhere, the token would travel in clear.
_FORGE_URL = r"^(https://[A-Za-z0-9.-]+|http://(localhost|127\.0\.0\.1))(:[0-9]+)?$"


class ForgeService(BaseService):
    """A server that hosts git repositories, and the token that opens an account."""

    type: ForgeKind = Field(..., description="Which forge the server runs")
    url: str = Field(
        ...,
        pattern=_FORGE_URL,
        description="Address of the server",
    )
    ssh_url: str | None = Field(
        default=None,
        # Neither may start with a hyphen: ssh would take it for an option.
        pattern=r"^ssh://[A-Za-z0-9_][\w.-]*@[A-Za-z0-9][A-Za-z0-9.-]*(:[0-9]+)?$",
        description=(
            "Where git signs in over SSH, when that is another host or port than usual,"
            " such as `ssh://git@git.example.com:2222`. Without it, `git@` and the host"
            " of `url`"
        ),
    )

    @property
    def host(self) -> str:
        """Return the host of the server's address, in lower case."""
        return (urlsplit(self.url).hostname or "").lower()

    @property
    @override
    def server(self) -> str:
        return urlsplit(self.url).netloc.lower()

    @property
    def has_nested_owners(self) -> bool:
        """Return whether an owner can be inside another, as in ``group/subgroup``."""
        return False

    @property
    def ssh_address(self) -> str:
        """Return who to sign in as over SSH, and where, as `ssh` takes it."""
        return self.ssh_url or f"git@{self.host}"

    def ssh_repository_url(self, full_name: str) -> str:
        """Return what git clones the repository *full_name* from, over SSH."""
        separator = "/" if self.ssh_url is not None else ":"
        return f"{self.ssh_address}{separator}{full_name}.git"


class GithubService(ForgeService):
    """A GitHub server, and the token that opens an account on it."""

    type: Literal["github"] = Field(..., description="GitHub")
    url: str = Field(
        default="https://github.com",
        pattern=_FORGE_URL,
        description="Address of the server, for GitHub Enterprise Server",
    )
    credential_id: CredentialId | None = Field(
        default=None,
        min_length=1,
        description=(
            "Id that the access token has in the `credential-provider`. When it is not"
            " set, or not found there, the token is the one that the `gh` command would"
            " use, from `GH_TOKEN`, `GITHUB_TOKEN` or the account it is signed in to"
        ),
    )

    @property
    @override
    def secret_fallback(self) -> SecretFallback:
        """Return where `gh` has the token of this server (``gh help environment``)."""
        host = self.host
        return SecretFallback(
            variables=(
                ("GH_TOKEN", "GITHUB_TOKEN")
                if host == "github.com" or host.endswith(".ghe.com")
                else ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
            ),
            command=("gh", "auth", "token", "--hostname", host),
            sign_in=("gh", "auth", "login", "--hostname", host),
        )


class GitlabService(ForgeService):
    """A GitLab server, and the token that opens an account on it."""

    type: Literal["gitlab"] = Field(..., description="GitLab")
    url: str = Field(
        default="https://gitlab.com",
        pattern=_FORGE_URL,
        description="Address of the server, for one of your own",
    )
    credential_id: CredentialId | None = Field(
        default=None,
        min_length=1,
        description=(
            "Id that the access token has in the `credential-provider`. Without it,"
            " only public projects are seen"
        ),
    )

    @property
    @override
    def has_nested_owners(self) -> bool:
        return True


class ForgejoService(ForgeService):
    """A Forgejo server, and the token that opens an account on it."""

    type: Literal["forgejo"] = Field(..., description="Forgejo")
    url: str = Field(
        ...,
        pattern=_FORGE_URL,
        description="Address of the server, such as `https://codeberg.org`",
    )
    credential_id: CredentialId | None = Field(
        default=None,
        min_length=1,
        description=(
            "Id that the access token has in the `credential-provider`. Without it,"
            " only public repositories are seen"
        ),
    )


class RcloneService(BaseService):
    """A remote of rclone's configuration, which holds the account's credentials."""

    type: Literal["rclone"] = Field(
        ...,
        description="Any storage that rclone supports",
    )
    remote: str = Field(
        ...,
        # The names rclone accepts. A colon or a comma would add options to it.
        pattern=r"^[\w.+@]([\w.+@ -]*[\w.+@-])?$",
        description="Name of the remote, as `rclone listremotes` shows it, without `:`",
    )
    config_file: str | None = Field(
        default=None,
        # Read on the host of the sync, whose home directory `~` is, unless it is sent.
        pattern=r"^~?/.*[^/]$",
        description=(
            "Path of the rclone configuration that has the remote, on the host that"
            " runs the sync, such as `~/.config/nbkp/rclone.conf`. Without it, the one"
            " that rclone uses by itself"
        ),
    )
    read_only: bool = Field(
        default=False,
        description=(
            "Whether nbkp can only read there, and so not give an id to the folders"
            " that syncs copy from. It then knows them by their address, and no sync"
            " may write there"
        ),
    )
    send_config_file: bool = Field(
        default=False,
        description=(
            "Whether `config-file` is on the machine that runs nbkp, which then sends"
            " a remote host a copy for each use, deleted afterwards. The file must be"
            " encrypted, so this takes a `credential-id`, and no remote in it may"
            " [renew its sign-in](#which-rclone-configurations-can-be-sent)"
        ),
    )
    credential_id: CredentialId | None = Field(
        default=None,
        min_length=1,
        description=(
            "Id that the password of rclone's configuration has in the"
            " `credential-provider`. Without it, rclone must be able to open its"
            " configuration by itself"
        ),
    )

    @model_validator(mode="after")
    def validate_sent_file(self) -> RcloneService:
        """Check that a configuration to send is named, and has a password."""
        missing = [
            field
            for field, value in (
                ("config-file", self.config_file),
                ("credential-id", self.credential_id),
            )
            if value is None
        ]
        if self.send_config_file and missing:
            raise config_error(
                ConfigValidationErrorKind.RCLONE_SEND_INCOMPLETE,
                service=self.slug,
                missing=missing,
            )
        return self


def _require_remote_repository(repository: str) -> str:
    """
    Return *repository*, unless it is a directory of the host that runs the sync.

    A path would hide that the sync depends on a volume, and on the syncs that read or
    write there. A sync endpoint says so, in the config.
    """
    # rclone takes what has no remote for a path, and ":local:" is one too.
    if not re.match(
        r"(?!local:|file:|rclone:(:local[:,]|[^:]*$|[^:]*/))[a-z0-9]+:",
        repository,
    ):
        raise config_error(
            ConfigValidationErrorKind.REPOSITORY_LOCAL_PATH,
            repository=repository,
        )
    return repository


RemoteRepository = Annotated[
    str,
    Field(pattern=r"^[^\r\n]+$"),
    AfterValidator(_require_remote_repository),
]
"""The address of a repository that is not on the host that runs its sync."""


class RepositoryService(BaseService):
    """
    An encrypted backup repository, and the secrets that reach and open it.

    It holds snapshots, in a format that only the tool that made it can read. So what
    makes a service a repository is that tool, restic or Borg 2, and not where the data
    is. These are repositories:

    - ``s3:https://s3.us-west-004.backblazeb2.com/my-bucket/docs``, in a bucket
    - ``rest:https://backup.example.com/docs``, on a server of restic's own
    - ``ssh://borg@backup.example.com/docs``, on a server that Borg reaches over SSH
    - one in a sync endpoint, so on a volume of the host that runs the sync

    The same bucket as a remote of rclone is not one, as it holds plain files. Neither
    is a git repository of a forge.
    """

    repository: str | None = None
    sync_endpoint: SyncEndpointSlug | None = Field(
        default=None,
        min_length=1,
        description=(
            "Sync endpoint that holds the repository, in its directory `repository`:"
            " for one on a volume of the host that runs the sync, such as a drive. Give"
            " this or `repository`. It has no `snapshots`"
        ),
    )
    credential_id: CredentialId
    credentials: SecretVariables

    @model_validator(mode="after")
    def _is_in_one_place(self) -> Self:
        if (self.repository is None) == (self.sync_endpoint is None):
            raise config_error(
                ConfigValidationErrorKind.REPOSITORY_PLACE,
                service=self.slug,
                has_both=self.repository is not None,
            )
        return self

    @property
    def secret_variables(self) -> dict[str, CredentialId]:
        """Return each variable its tool needs, with the id of its secret."""
        raise NotImplementedError

    @property
    @override
    def credential_ids(self) -> tuple[CredentialId, ...]:
        return tuple(dict.fromkeys(self.secret_variables.values()))

    @property
    def is_on_host(self) -> bool:
        """
        Return whether only the host that runs the sync can tell where it is.

        It is then on a volume there, or a remote of that host's rclone.
        """
        return self.repository is None or self.repository.startswith("rclone:")


def _check_repository(repository: str) -> str:
    # restic takes the password of a server from the environment instead.
    if re.search(r"://[^/@]*:[^/@]*@", repository):
        raise config_error(ConfigValidationErrorKind.RESTIC_URL_WITH_PASSWORD)
    return repository


_REPOSITORY_PASSWORD = "RESTIC_PASSWORD"  # noqa: S105 -- a variable name


def _check_secret_variables(variables: SecretVariables) -> SecretVariables:
    """Return *variables*, unless one is for nbkp to set, or turns restic elsewhere."""
    for name in variables:
        if name.startswith("RESTIC_") and not name.startswith("RESTIC_REST_"):
            raise config_error(
                ConfigValidationErrorKind.RESERVED_RESTIC_VARIABLE,
                variable=name,
            )
    return variables


class ResticService(RepositoryService):
    """An encrypted restic repository, and the secrets that reach and open it."""

    type: Literal["restic"] = Field(
        ...,
        description="An encrypted restic repository",
    )
    repository: (
        Annotated[
            RemoteRepository,
            AfterValidator(_check_repository),
        ]
        | None
    ) = Field(
        default=None,
        description=(
            "Address of the repository, as restic's `--repo` takes it, such as"
            " `s3:https://s3.us-west-004.backblazeb2.com/my-bucket/docs`. For one in a"
            " directory of the host that runs the sync, give `sync-endpoint` instead"
        ),
    )
    credential_id: CredentialId = Field(
        ...,
        min_length=1,
        description=(
            "Id that the password of the repository has in the `credential-provider`."
            " All the data is encrypted with it"
        ),
    )
    credentials: Annotated[
        SecretVariables,
        AfterValidator(_check_secret_variables),
    ] = Field(
        default_factory=dict,
        description=(
            "Secrets that open the storage, as the environment variables restic reads:"
            " the name of each, and the id its secret has in the `credential-provider`,"
            " such as `{AWS_ACCESS_KEY_ID: b2-key-id, AWS_SECRET_ACCESS_KEY: b2-key}`"
        ),
    )

    @property
    @override
    def secret_variables(self) -> dict[str, CredentialId]:
        return {**self.credentials, _REPOSITORY_PASSWORD: self.credential_id}


def _check_borg_repository(repository: str) -> str:
    # The password of a server, or the key of a bucket: `s3:<key>:<secret>@...`.
    if re.search(
        r"://[^/@]*:[^/@]*@|^(?!rclone:)[a-z0-9]+:[^/@]*:[^/@]*@",
        repository,
    ):
        raise config_error(ConfigValidationErrorKind.BORG_URL_WITH_PASSWORD)
    return repository


def _check_borg_variables(variables: SecretVariables) -> SecretVariables:
    """Return *variables*, unless one is for nbkp to set, or turns Borg elsewhere."""
    for name in variables:
        if name.startswith("BORG_"):
            raise config_error(
                ConfigValidationErrorKind.RESERVED_BORG_VARIABLE,
                variable=name,
            )
    return variables


class BorgService(RepositoryService):
    """An encrypted Borg 2 repository, and the secrets that reach and open it."""

    type: Literal["borg"] = Field(
        ...,
        description="An encrypted Borg 2 repository",
    )
    repository: (
        Annotated[
            RemoteRepository,
            AfterValidator(_check_borg_repository),
        ]
        | None
    ) = Field(
        default=None,
        description=(
            "Address of the repository, as Borg's `--repo` takes it, such as"
            " `ssh://me@nas.local//srv/borg`. For one in a directory of the host that"
            " runs the sync, give `sync-endpoint` instead"
        ),
    )
    credential_id: CredentialId = Field(
        ...,
        min_length=1,
        description=(
            "Id of the credential that holds the passphrase of the repository, as the"
            " `credential-provider` stores it. **Keep a copy outside of this machine**:"
            " without it, nobody can read the backup"
        ),
    )
    credentials: Annotated[
        SecretVariables,
        AfterValidator(_check_borg_variables),
    ] = Field(
        default_factory=dict[str, CredentialId],
        description=(
            "Secrets that open the storage, as the environment variables that Borg, or"
            " the rclone it starts, reads: `{VARIABLE: credential-id}`, such as"
            " `{RCLONE_CONFIG_PASS: rclone}`"
        ),
    )

    @property
    @override
    def secret_variables(self) -> dict[str, CredentialId]:
        return {**self.credentials, "BORG_PASSPHRASE": self.credential_id}


DatabaseKind = Literal["postgresql", "mysql", "mariadb"]
"""The database servers nbkp uses, as the `type` of a service names them."""


class DatabaseService(BaseService):
    """A database server, and the user that may dump what is on it."""

    type: DatabaseKind = Field(
        ...,
        description="The database, which decides the tools that dump it",
    )
    host: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_.:/%-]+$",
        description=(
            "Address of the server, as seen from the host that holds the sync's"
            " destination. Without it, that host itself, through a local socket"
        ),
    )
    port: int | None = Field(
        default=None,
        ge=1,
        le=65535,
        description="Port of the server, when not the usual one",
    )
    user: str | None = Field(
        default=None,
        min_length=1,
        description="Database user to sign in as. Without it, the tool's own default",
    )
    credential_id: CredentialId | None = Field(
        default=None,
        min_length=1,
        description=(
            "Id that the user's password has in the `credential-provider`. Without it,"
            " the tools use your own setup, such as `~/.pgpass` or `~/.my.cnf`"
        ),
    )

    @property
    def address(self) -> str:
        """Return where the server is, for display."""
        user = f"{self.user}@" if self.user is not None else ""
        return f"{user}{self.server}"

    @property
    @override
    def server(self) -> str:
        port = f":{self.port}" if self.port is not None else ""
        return f"{self.host or 'localhost'}{port}"


Service = Annotated[
    GithubService
    | GitlabService
    | ForgejoService
    | RcloneService
    | ResticService
    | BorgService
    | DatabaseService,
    Field(discriminator="type"),
]
"""Any service."""
