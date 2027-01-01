"""The config models of a sync endpoint and its snapshot settings."""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from nbkp.config.protocol.base import ConfigModel
from nbkp.config.protocol.retention import RetentionConfig, refuse_max_snapshots
from nbkp.config.protocol.slugs import SLUG_RULE, SyncEndpointSlug, VolumeSlug
from nbkp.config.protocol.subdir import Subdir

SnapshotEngine = Literal["btrfs", "hard-link", "reflink", "zfs"]

SnapshotMode = Literal["none"] | SnapshotEngine


InPlaceSnapshotEngine = Literal["btrfs", "reflink", "zfs"]
"""An engine that can snapshot a folder in use. Hard links cannot: they share the file
itself, so editing it in place would change the snapshot too."""


class SnapshotsConfig(ConfigModel):
    """The engine that takes a sync endpoint's snapshots, and which to keep."""

    engine: SnapshotEngine = Field(..., description="What takes the snapshots")
    retention_rules: RetentionConfig | None = Field(
        default=None,
        description="Which snapshots to keep (`null` = all of them)",
    )
    suggest_stronger_engine: bool = Field(
        default=True,
        description=(
            "Whether `preflight check` may suggest a stronger engine that the"
            " filesystem has. `false` keeps this one without a word"
        ),
    )

    _refuse_max_snapshots = model_validator(mode="before")(refuse_max_snapshots)


class InPlaceSnapshotsConfig(ConfigModel):
    """What takes the in-place snapshots of a folder, and which to keep."""

    engine: InPlaceSnapshotEngine = Field(
        ...,
        description="What takes the snapshots, on the filesystem of the folder",
    )
    retention_rules: RetentionConfig | None = Field(
        default=None,
        description="Which snapshots to keep (`null` = all of them)",
    )
    suggest_stronger_engine: bool = Field(
        default=True,
        description=(
            "Whether `preflight check` may suggest a stronger engine that the"
            " filesystem has. `false` keeps this one without a word"
        ),
    )

    _refuse_max_snapshots = model_validator(mode="before")(refuse_max_snapshots)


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
    subdir: Subdir = Field(
        default=None,
        description=(
            "Subdirectory within the volume. Empty and `.` segments are dropped"
            " (`/photos/./2024/` is `photos/2024`); a `..` segment is rejected."
        ),
    )

    snapshots: SnapshotsConfig | None = Field(
        default=None,
        description=(
            "Snapshots of what syncs write here. The folder then holds `snapshots/`"
            " and `latest`, and no longer the files themselves. Without it, the files"
            " are in the folder itself"
        ),
    )
    in_place_snapshots: Literal[False] | InPlaceSnapshotsConfig | None = Field(
        default=None,
        description=(
            "Snapshots of the folder where it is, which stays a plain folder, in place"
            " of those its volume sets. `false`: none. Not together with `snapshots`"
        ),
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
    def captures_written_folder(self) -> bool:
        """Return whether syncs write the folder that the snapshots capture."""
        return self.has_staging

    @property
    def retention_rules(self) -> RetentionConfig | None:
        """
        Which snapshots to keep.

        ``None``: all of them, or no snapshots.
        """
        return None if self.snapshots is None else self.snapshots.retention_rules
