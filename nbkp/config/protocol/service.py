"""The config models of services: what holds data outside nbkp's volumes."""

from dataclasses import dataclass
from typing import Annotated, Literal, override
from urllib.parse import urlsplit

from pydantic import Field, model_validator

from nbkp.config.protocol.base import ConfigModel
from nbkp.config.protocol.credentials import CredentialId
from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.slugs import SLUG_RULE, ServiceSlug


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
    """What every service has, whatever holds the data."""

    slug: Annotated[ServiceSlug, SLUG_RULE]
    credential_id: CredentialId | None = Field(
        default=None,
        min_length=1,
        description="Id that the service's secret has in the `credential-provider`",
    )

    @property
    def secret_fallback(self) -> SecretFallback | None:
        """Return where else the secret may be, ``None`` for nowhere."""
        return None


class GithubService(BaseService):
    """A GitHub server, and the token that opens an account on it."""

    type: Literal["github"] = Field(..., description="GitHub")
    url: str = Field(
        default="https://github.com",
        pattern=r"^https://[A-Za-z0-9.-]+(:[0-9]+)?$",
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
        host = (urlsplit(self.url).hostname or "").lower()
        return SecretFallback(
            variables=(
                ("GH_TOKEN", "GITHUB_TOKEN")
                if host == "github.com" or host.endswith(".ghe.com")
                else ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
            ),
            command=("gh", "auth", "token", "--hostname", host),
            sign_in=("gh", "auth", "login", "--hostname", host),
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


class DatabaseService(BaseService):
    """A database server, and the user that may dump what is on it."""

    type: Literal["postgresql", "mysql", "mariadb"] = Field(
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
        port = f":{self.port}" if self.port is not None else ""
        return f"{user}{self.host or 'localhost'}{port}"


Service = Annotated[
    GithubService | RcloneService | DatabaseService,
    Field(discriminator="type"),
]
"""Any service."""
