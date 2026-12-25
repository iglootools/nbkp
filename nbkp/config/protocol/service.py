"""The config models of services: what holds data outside nbkp's volumes."""

from typing import Annotated, Literal, override
from urllib.parse import urlsplit

from pydantic import Field

from nbkp.config.protocol.base import ConfigModel, Slug


class BaseService(ConfigModel):
    """What every service has, whatever holds the data."""

    slug: Slug
    credential_id: str | None = Field(
        default=None,
        min_length=1,
        description="Id that the service's secret has in the `credential-provider`",
    )

    @property
    def secret_variables(self) -> tuple[str, ...]:
        """
        Return the environment variables that may hold the secret, first one first.

        They are those the service's own tool reads, and used when the
        ``credential-provider`` has no secret for the service.
        """
        return ()


class GithubService(BaseService):
    """A GitHub server, and the token that opens an account on it."""

    type: Literal["github"] = Field(..., description="GitHub")
    url: str = Field(
        default="https://github.com",
        pattern=r"^https://[A-Za-z0-9.-]+(:[0-9]+)?$",
        description="Address of the server, for GitHub Enterprise Server",
    )
    credential_id: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Id that the access token has in the `credential-provider`. When it is not"
            " set, or not found there, the token is the one that the `gh` command would"
            " use, from `GH_TOKEN` or `GITHUB_TOKEN`"
        ),
    )

    @property
    @override
    def secret_variables(self) -> tuple[str, ...]:
        """Return the variables `gh` reads for this server (``gh help environment``)."""
        host = (urlsplit(self.url).hostname or "").lower()
        return (
            ("GH_TOKEN", "GITHUB_TOKEN")
            if host == "github.com" or host.endswith(".ghe.com")
            else ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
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
    credential_id: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Id that the password of rclone's configuration has in the"
            " `credential-provider`. Without it, rclone must be able to open its"
            " configuration by itself"
        ),
    )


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
    credential_id: str | None = Field(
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
