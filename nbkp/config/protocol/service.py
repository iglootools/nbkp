"""The config models of services: what holds data outside nbkp's volumes."""

from typing import Annotated, Literal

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
            "Id that the access token has in the `credential-provider`. Without a"
            " token, only public repositories can be seen, and only 60 requests an hour"
            " are allowed"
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
    credential_id: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Id that the password of rclone's configuration has in the"
            " `credential-provider`. Without it, rclone must be able to open its"
            " configuration by itself"
        ),
    )


Service = Annotated[GithubService | RcloneService, Field(discriminator="type")]
"""Any service."""
