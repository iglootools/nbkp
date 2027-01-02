"""The config model of an rclone sync."""

import posixpath
import re
from typing import Annotated, ClassVar, Literal, override

from pydantic import AfterValidator, Field

from nbkp.config.protocol.ends import CloudFolder
from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.routes import Route, Unserviced
from nbkp.config.protocol.slugs import ServiceSlug, SyncEndSlug, SyncSlug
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

    An export has the service as its destination, and an import as its source.
    """

    routes: ClassVar = (
        Route((Unserviced.SYNC_ENDPOINT,), ("rclone",)),
        Route(("rclone",), (Unserviced.SYNC_ENDPOINT,)),
    )

    type: Literal["rclone"] = Field(
        default="rclone",
        description="What moves the data: rclone",
    )
    source: SyncEndSlug = Field(
        ...,
        min_length=1,
        description=(
            "Sync endpoint to copy to a service, or service to copy to a sync endpoint"
        ),
    )
    source_subdir: Subdir = Field(
        default=None,
        description=(
            "Directory of `source` to copy, rather than all of it, when that is a sync"
            " endpoint. For a part of a service, set `path`. The service gets"
            " what is in it, without its path, and `filters` start from it"
        ),
    )
    destination: SyncEndSlug = Field(
        ...,
        min_length=1,
        description="Service to copy into, or sync endpoint when `source` is a service",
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
            "Other syncs of the config that may write to the same folder although nbkp"
            " cannot prove that it is safe. **You guarantee** that no file passes the"
            " filters of both: they would delete each other's files"
        ),
    )

    @property
    @override
    def edits_in_place(self) -> bool:
        """Return ``True``: it does when only the time of a file differs."""
        return True

    @override
    def end_on(self, service: ServiceSlug) -> CloudFolder:
        """Return the folder on *service*."""
        # Not without a leading slash, which leads elsewhere on a service such as SFTP.
        path = posixpath.normpath(self.path) if self.path else ""
        return CloudFolder(service, path)

    @property
    def path_segments(self) -> tuple[str, ...]:
        """Return the folders ``path`` goes through."""
        return tuple(segment for segment in self.path.split("/") if segment)
