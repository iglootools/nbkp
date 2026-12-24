"""The config model of a GitHub sync."""

from typing import Annotated, Literal, override

from pydantic import Field

from nbkp.config.protocol.sync_base import ServiceSyncConfig


class GithubSyncConfig(ServiceSyncConfig):
    """A sync that mirrors the repositories of GitHub accounts, new ones included."""

    type: Literal["github"] = Field(
        default="github",
        description="What moves the data: git, once GitHub has listed the repositories",
    )
    source: None = Field(
        default=None,
        description="A GitHub sync has none: it reads from its `service`",
    )
    service: str = Field(
        ...,
        min_length=1,
        description="Slug of the `services` entry to read from",
    )
    owners: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")]] = Field(
        default_factory=list,
        description=(
            "Users and organizations whose repositories are mirrored. Without any,"
            " those of the account the token belongs to"
        ),
    )
    exclude: list[Annotated[str, Field(min_length=1)]] = Field(
        default_factory=list,
        description=(
            "Repositories to leave out, as patterns that match `name` or `owner/name`"
            ' without case, such as `["*-archive", "iglootools/scratch"]`'
        ),
    )
    forks: bool = Field(default=True, description="Whether to mirror forks too")
    protocol: Literal["ssh", "https"] = Field(
        default="ssh",
        description=(
            "How git signs in to GitHub: `ssh`, with the SSH key of the host that holds"
            " the destination, or `https`, with the token of the service"
        ),
    )
    destination: str = Field(
        ...,
        min_length=1,
        description="Sync endpoint the mirrors go into, as bare repositories",
    )

    @property
    @override
    def service_types(self) -> tuple[str, ...]:
        return ("github",)
