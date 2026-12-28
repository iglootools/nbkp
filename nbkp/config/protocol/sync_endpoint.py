"""The config models of a sync endpoint and its snapshot settings."""

from typing import Annotated, Literal

from pydantic import Field, field_validator

from nbkp.config.protocol.base import ConfigModel
from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.slugs import SLUG_RULE, SyncEndpointSlug, VolumeSlug

SnapshotEngine = Literal["btrfs", "hard-link", "reflink", "zfs"]

SnapshotMode = Literal["none"] | SnapshotEngine


class SnapshotsConfig(ConfigModel):
    """The engine that takes a sync endpoint's snapshots, and how many to keep."""

    engine: SnapshotEngine = Field(..., description="What takes the snapshots")
    max_snapshots: int | None = Field(
        default=None,
        ge=1,
        description="Maximum snapshots to keep (`null` = unlimited)",
    )


class SyncEndpoint(ConfigModel):
    """
    A reusable sync endpoint: volume + optional subdir + snapshots.

    Defined at the top level of the config under ``sync-endpoints``
    and referenced by slug from ``syncs``.  When used as a
    destination, snapshot config controls how backups are stored.
    When used as a source, snapshot config tells rsync to read
    from the ``latest/`` directory instead of the volume root.
    """

    slug: Annotated[SyncEndpointSlug, SLUG_RULE]
    volume: VolumeSlug = Field(..., min_length=1, description="Volume slug")
    subdir: str | None = Field(
        default=None,
        description=(
            "Subdirectory within the volume. Empty and `.` segments are dropped"
            " (`/photos/./2024/` is `photos/2024`); a `..` segment is rejected."
        ),
    )

    @field_validator("subdir", mode="before")
    @classmethod
    def normalize_subdir(cls, v: object) -> object:
        """
        Return the subdir in canonical form, or ``None`` if nothing is left.

        Empty and ``.`` segments are dropped, so that equivalent spellings
        compare equal in the duplicate and nested location checks. A ``..``
        segment is an ``invalid-subdir`` error: it could point outside the
        volume and its sentinel.
        """
        # Non-strings pass through so pydantic rejects them (e.g. an unquoted
        # ``subdir: 2024``) instead of silently targeting the volume root.
        match v:
            case str():
                segments = [s for s in v.split("/") if s not in {"", "."}]
                if ".." in segments:
                    raise config_error(
                        ConfigValidationErrorKind.INVALID_SUBDIR,
                        subdir=v,
                    )
                else:
                    return "/".join(segments) or None
            case _:
                return v

    snapshots: SnapshotsConfig | None = Field(
        default=None,
        description="Snapshot config. Without it, the endpoint keeps no snapshots",
    )

    @property
    def snapshot_mode(self) -> SnapshotMode:
        """Return the snapshot engine, or ``"none"`` without snapshots."""
        return "none" if self.snapshots is None else self.snapshots.engine

    @property
    def has_staging(self) -> bool:
        """
        Return whether a sync writes into ``staging/``, which is then snapshotted.

        Hard-link snapshots have none: the sync writes into the new one directly.
        """
        match self.snapshot_mode:
            case "btrfs" | "reflink" | "zfs":
                return True
            case "hard-link" | "none":
                return False

    @property
    def max_snapshots(self) -> int | None:
        """
        How many snapshots to keep.

        ``None``: unlimited or no snapshots.
        """
        return None if self.snapshots is None else self.snapshots.max_snapshots
