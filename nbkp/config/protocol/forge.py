"""The config model of a sync of a forge: a server that hosts git repositories."""

from typing import Annotated, Literal, Self, get_args, override

from pydantic import Field, model_validator

from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.service import ForgeKind
from nbkp.config.protocol.slugs import ServiceSlug, SyncEndpointSlug
from nbkp.config.protocol.sync_base import ServiceSyncConfig

_NAME = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"
_OWNER = rf"^{_NAME}(/{_NAME})*$"


class ForgeSyncConfig(ServiceSyncConfig):
    """A sync that mirrors the repositories of a forge's accounts, new ones included."""

    type: Literal["forge"] = Field(
        default="forge",
        description=(
            "What moves the data: git, once the forge has listed the repositories"
        ),
    )
    source: None = Field(
        default=None,
        description="A forge sync has none: it reads from its `service`",
    )
    service: ServiceSlug = Field(
        ...,
        min_length=1,
        description="Slug of the `services` entry to read from",
    )
    owners: list[Annotated[str, Field(pattern=_OWNER)]] = Field(
        default_factory=list,
        description=(
            "Users, organizations and groups whose repositories are mirrored. Without"
            " any, those of the account the token belongs to"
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
    wikis: bool = Field(
        default=True,
        description="Whether to mirror the wikis of the repositories too",
    )
    lfs: bool = Field(
        default=True,
        description=(
            "Whether to also fetch the files that Git LFS keeps out of a repository."
            " Only a repository that uses it needs `git-lfs`"
        ),
    )
    protocol: Literal["ssh", "https"] = Field(
        default="ssh",
        description=(
            "How git signs in to the forge: `ssh`, with the SSH key of the host that"
            " holds the destination, or `https`, with the token of the service"
        ),
    )
    layout: Literal["nested", "flat"] = Field(
        default="nested",
        description=(
            "Where the mirrors go in `destination`: `nested`, as"
            " `<server>/<owner>/<name>.git`, or `flat`, as `<name>.git`, for at most"
            " one owner"
        ),
    )
    destination: SyncEndpointSlug = Field(
        ...,
        min_length=1,
        description="Sync endpoint the mirrors go into, as bare repositories",
    )

    @property
    @override
    def service_types(self) -> tuple[str, ...]:
        return tuple(str(kind) for kind in get_args(ForgeKind))

    @model_validator(mode="after")
    def _check_layout(self) -> Self:
        # Two owners may each have a repository of the same name, now or later.
        if self.layout == "flat" and len(self.owners) > 1:
            raise config_error(ConfigValidationErrorKind.FORGE_FLAT_OWNERS)
        return self
