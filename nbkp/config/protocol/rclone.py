"""The config model of an rclone sync."""

import re
from typing import Annotated, Literal, override

from pydantic import AfterValidator, Field, model_validator

from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.slugs import ServiceSlug, SyncEndpointSlug, SyncSlug
from nbkp.config.protocol.subdir import Subdir
from nbkp.config.protocol.sync_base import ServiceSyncConfig
from nbkp.config.protocol.system_files import SystemFilters, every_preset

# One item for each option, so that no item can be taken for a path to copy.
_OPTION = re.compile(r"--(?P<name>[a-z0-9][a-z0-9-]*)(=.*)?", re.DOTALL)

# What nbkp sets itself, or what would undo a protection: deleting the sentinels,
# or reporting a copy that was not made.
_RESERVED_OPTION = re.compile(
    r"ask-password|config|password-command|dry-run|interactive|links"
    r"|delete-excluded|exclude(-from)?|files-from(-raw)?|filter(-from)?|include(-from)?",
)


def _check_option(option: str) -> str:
    match = _OPTION.fullmatch(option)
    if match is None:
        raise config_error(
            ConfigValidationErrorKind.INVALID_RCLONE_OPTION,
            option=option,
        )
    if _RESERVED_OPTION.fullmatch(match["name"]):
        raise config_error(
            ConfigValidationErrorKind.RESERVED_RCLONE_OPTION,
            option=f"--{match['name']}",
        )
    return option


def _check_path(path: str) -> str:
    if {".", ".."} & {*path.split("/")} or (path and not path.isprintable()):
        raise config_error(ConfigValidationErrorKind.INVALID_RCLONE_PATH, path=path)
    return path


class RcloneSyncConfig(ServiceSyncConfig):
    """
    A sync that copies between a sync endpoint and a cloud storage service.

    An export has a source endpoint, and an import a destination one.
    """

    type: Literal["rclone"] = Field(
        default="rclone",
        description="What moves the data: rclone",
    )
    service: ServiceSlug = Field(
        ...,
        min_length=1,
        description="Slug of the `services` entry to write to or read from",
    )
    source: SyncEndpointSlug | None = Field(
        default=None,
        min_length=1,
        description=(
            "Sync endpoint to copy to the service. Give this or `destination`"
        ),
    )
    source_subdir: Subdir = Field(
        default=None,
        description=(
            "Directory of `source` to copy, rather than all of it. The service gets"
            " what is in it, without its path, and `filters` start from it"
        ),
    )
    destination: SyncEndpointSlug | None = Field(
        default=None,
        min_length=1,
        description="Sync endpoint to copy the service's files into",
    )
    path: Annotated[str, AfterValidator(_check_path)] = Field(
        ...,
        description=(
            "Folder on the service, starting with the bucket where there are buckets."
            ' `""` is all of it'
        ),
    )
    system_filters: SystemFilters = Field(default_factory=every_preset)
    filters: list[Annotated[str, Field(pattern=r"^[+-] \S")]] = Field(
        default_factory=list,
        description=(
            "[rclone filter rules](https://rclone.org/filtering/), the first that"
            ' matches a file wins, such as `["- *.tmp", "- /cache/**"]`'
        ),
    )
    options: list[Annotated[str, AfterValidator(_check_option)]] = Field(
        default_factory=list,
        description=(
            "More options for `rclone sync`, one an item, such as"
            ' `["--bwlimit=2M", "--fast-list"]`'
        ),
    )

    unsafe_share_folder_with: list[SyncSlug] = Field(
        default_factory=list,
        description=(
            "Other syncs that may write to the same folder although nbkp cannot prove"
            " that it is safe, such as those of another machine. **You guarantee** that"
            " no file passes the filters of both: they would delete each other's files"
        ),
    )

    @property
    @override
    def service_types(self) -> tuple[str, ...]:
        return ("rclone",)

    @property
    def path_segments(self) -> tuple[str, ...]:
        """Return the folders ``path`` goes through."""
        return tuple(segment for segment in self.path.split("/") if segment)

    @model_validator(mode="after")
    def validate_direction(self) -> RcloneSyncConfig:
        """Check that it exports or imports, and that only an export has its options."""
        if (self.source is None) == (self.destination is None):
            raise config_error(
                ConfigValidationErrorKind.RCLONE_DIRECTION,
                sync=self.slug,
            )
        if self.source_subdir is not None and self.source is None:
            raise config_error(
                ConfigValidationErrorKind.RCLONE_SUBDIR_WITHOUT_SOURCE,
                sync=self.slug,
            )
        if self.unsafe_share_folder_with and (
            self.source is None or self.slug in self.unsafe_share_folder_with
        ):
            raise config_error(
                ConfigValidationErrorKind.RCLONE_SHARES_NO_FOLDER,
                sync=self.slug,
            )
        return self
