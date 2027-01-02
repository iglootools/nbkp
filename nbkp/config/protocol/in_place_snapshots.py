"""
Snapshots of folders where they are, on the volume those folders are on.

The config says which engine takes them, for a whole volume or for one sync endpoint.
:func:`resolve_in_place_snapshots` finds the folders this applies to, and
:func:`derive_in_place_snapshots` turns each into a sync of its own. It reads the
folder, so it runs after a sync that writes it. The syncs that copy the folder further
then read its ``latest``, as they would for any endpoint with snapshots. So the order of
the syncs, what a failure cancels, retention and the preflight checks need no rule of
their own.
"""

from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import ClassVar, Literal, override

from pydantic import Field

from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.routes import BETWEEN_SYNC_ENDPOINTS
from nbkp.config.protocol.slugs import SyncEndpointSlug, SyncSlug, VolumeSlug
from nbkp.config.protocol.subdir import Directory
from nbkp.config.protocol.sync_base import BaseSyncConfig
from nbkp.config.protocol.sync_endpoint import (
    InPlaceSnapshotsConfig,
    SnapshotsConfig,
    SyncEndpoint,
)

_HIDDEN_PREFIX = ".nbkp-"
"""What every sync leaves out: see the sentinel filters of the sync engines."""

DEFAULT_IN_PLACE_SNAPSHOTS_DIR = f"{_HIDDEN_PREFIX}snapshots"
"""Where the in-place snapshots of a volume are, unless the config says otherwise."""


class VolumeInPlaceSnapshotsConfig(InPlaceSnapshotsConfig):
    """The in-place snapshots of every sync endpoint on a volume."""

    directory: Directory = Field(
        default=DEFAULT_IN_PLACE_SNAPSHOTS_DIR,
        description=(
            "Directory of the volume that holds them, each sync endpoint's below its"
            " own `subdir`. A sync endpoint that is the whole volume needs a name that"
            " starts with `.nbkp-`, which every sync leaves out"
        ),
    )


class InPlaceSnapshotsEndpoint(SyncEndpoint):
    """Where the in-place snapshots are. Derived, never in a config file."""

    # Longer than what SLUG_RULE allows, as it is made from another slug.
    slug: SyncEndpointSlug
    captures: str | None
    """The ``subdir`` of the folder that a snapshot captures."""
    written: bool = False
    """Whether a sync writes that folder."""

    @property
    @override
    def has_staging(self) -> bool:
        """Return ``False``: the folder itself is captured."""
        return False

    @property
    @override
    def captures_written_folder(self) -> bool:
        return self.written


class InPlaceSnapshotSyncConfig(BaseSyncConfig):
    """
    A sync that only takes a snapshot of its source. Derived, never in a config file.

    It copies nothing: its destination is where the in-place snapshots are.
    """

    routes: ClassVar = (BETWEEN_SYNC_ENDPOINTS,)

    slug: SyncSlug
    type: Literal["in-place-snapshot"] = "in-place-snapshot"
    source: SyncEndpointSlug
    destination: SyncEndpointSlug


@dataclass(frozen=True)
class InPlaceSnapshots:
    """The in-place snapshots of one folder, as the config resolves them."""

    source: SyncEndpoint
    """The folder: the source of the sync that takes them."""
    settings: VolumeInPlaceSnapshotsConfig
    enabled: bool
    """Whether an enabled sync uses the folder, or none does."""
    written: bool
    """Whether a sync writes the folder."""

    @property
    def sync_slug(self) -> SyncSlug:
        """Return the name of the sync that takes them."""
        return SyncSlug(f"snapshot-{self.source.slug}")

    @property
    def endpoint_slug(self) -> SyncEndpointSlug:
        """Return the name of the endpoint that holds them."""
        return SyncEndpointSlug(f"{self.source.slug}-in-place-snapshots")

    @property
    def subdir(self) -> str:
        """Return the directory of the volume that holds them."""
        directory, below = self.settings.directory, self.source.subdir
        return directory if below is None else f"{directory}/{below}"


def resolve_in_place_snapshots(
    volume_settings: Mapping[VolumeSlug, VolumeInPlaceSnapshotsConfig | None],
    endpoints: Mapping[SyncEndpointSlug, SyncEndpoint],
    syncs: Mapping[SyncSlug, BaseSyncConfig],
    destination_of: Callable[[BaseSyncConfig], SyncEndpointSlug | None],
) -> list[InPlaceSnapshots]:
    """
    Return the snapshots of each sync endpoint that asks for some, or whose volume does.

    Whether a sync writes the endpoint makes no difference. One with ``snapshots`` has a
    history already. What a volume asks for leaves out a folder that is only read by
    syncs that need the original (see ``reads_in_place_snapshots``), and one whose
    content has a history of its own (see ``keeps_history``).
    """
    users = {
        slug: [
            sync
            for sync in syncs.values()
            if slug in (sync.source, destination_of(sync))
            and not isinstance(sync, InPlaceSnapshotSyncConfig)
        ]
        for slug in endpoints
    }
    return [
        InPlaceSnapshots(
            source=endpoint,
            settings=settings,
            enabled=not users[slug] or any(sync.enabled for sync in users[slug]),
            written=any(destination_of(sync) == slug for sync in users[slug]),
        )
        for slug, endpoint in endpoints.items()
        if endpoint.snapshots is None
        and (
            endpoint.in_place_snapshots is not None
            or not (
                _only_original_read(slug, users[slug])
                or any(
                    sync.keeps_history and destination_of(sync) == slug
                    for sync in users[slug]
                )
            )
        )
        if (settings := _settings_of(endpoint, volume_settings[endpoint.volume]))
        is not None
    ]


def _only_original_read(
    slug: SyncEndpointSlug,
    users: Sequence[BaseSyncConfig],
) -> bool:
    return bool(users) and all(
        sync.source == slug and not sync.reads_in_place_snapshots for sync in users
    )


def _settings_of(
    endpoint: SyncEndpoint,
    volume: VolumeInPlaceSnapshotsConfig | None,
) -> VolumeInPlaceSnapshotsConfig | None:
    """Return what applies to *endpoint*: its own settings, else its volume's."""
    match endpoint.in_place_snapshots:
        case False:
            return None
        case None:
            return volume
        case own:
            return VolumeInPlaceSnapshotsConfig(
                engine=own.engine,
                retention_rules=own.retention_rules,
                suggest_stronger_engine=own.suggest_stronger_engine,
                directory=(
                    volume.directory
                    if volume is not None
                    else DEFAULT_IN_PLACE_SNAPSHOTS_DIR
                ),
            )


def derive_in_place_snapshots(
    snapshots: InPlaceSnapshots,
) -> tuple[InPlaceSnapshotsEndpoint, InPlaceSnapshotSyncConfig]:
    """Return the endpoint that holds *snapshots*, and the sync that takes them."""
    source, settings = snapshots.source, snapshots.settings
    return (
        InPlaceSnapshotsEndpoint(
            slug=snapshots.endpoint_slug,
            volume=source.volume,
            subdir=snapshots.subdir,
            snapshots=SnapshotsConfig(
                engine=settings.engine,
                retention_rules=settings.retention_rules,
            ),
            captures=source.subdir,
            written=snapshots.written,
        ),
        InPlaceSnapshotSyncConfig(
            slug=snapshots.sync_slug,
            source=source.slug,
            destination=snapshots.endpoint_slug,
            enabled=snapshots.enabled,
        ),
    )


def in_place_snapshot_errors(
    resolved: list[InPlaceSnapshots],
    endpoints: Mapping[SyncEndpointSlug, SyncEndpoint],
    services: Collection[str],
    syncs: Mapping[SyncSlug, BaseSyncConfig],
) -> Iterator[ValueError]:
    """Yield what is wrong with where the in-place snapshots would go."""
    yield from (
        config_error(ConfigValidationErrorKind.TWO_KINDS_OF_SNAPSHOTS, endpoint=slug)
        for slug, endpoint in endpoints.items()
        # False asks for nothing, so it is right anywhere.
        if isinstance(endpoint.in_place_snapshots, InPlaceSnapshotsConfig)
        and endpoint.snapshots is not None
    )
    for snapshots in resolved:
        yield from _location_errors(snapshots, endpoints)
        yield from (
            config_error(
                ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_SLUG_TAKEN,
                endpoint=snapshots.source.slug,
                slug=slug,
                section=section,
            )
            for section, slug, taken in (
                ("syncs", snapshots.sync_slug, snapshots.sync_slug in syncs),
                (
                    "sync-endpoints",
                    snapshots.endpoint_slug,
                    snapshots.endpoint_slug in endpoints,
                ),
                (
                    "services",
                    snapshots.endpoint_slug,
                    snapshots.endpoint_slug in services,
                ),
            )
            if taken
        )


def _location_errors(
    snapshots: InPlaceSnapshots,
    endpoints: Mapping[SyncEndpointSlug, SyncEndpoint],
) -> Iterator[ValueError]:
    source, directory = snapshots.source, snapshots.settings.directory
    if source.subdir is None:
        # A btrfs or ZFS snapshot of the volume holds this directory too, so only the
        # name every sync leaves out keeps the older snapshots out of the backups.
        if not directory.startswith(_HIDDEN_PREFIX):
            yield config_error(
                ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_NOT_HIDDEN,
                endpoint=source.slug,
                volume=source.volume,
                directory=directory,
            )
        return
    yield from (
        config_error(
            ConfigValidationErrorKind.IN_PLACE_SNAPSHOTS_OVERLAP,
            endpoint=source.slug,
            volume=source.volume,
            directory=snapshots.subdir,
            other=slug,
            other_subdir=other.subdir,
        )
        for slug, other in endpoints.items()
        if other.volume == source.volume
        and other.subdir is not None
        and _overlaps(snapshots.subdir, other.subdir)
    )


def _overlaps(path_a: str, path_b: str) -> bool:
    """Return whether one of two directories is the other, or is inside it."""
    return f"{path_a}/".startswith(f"{path_b}/") or f"{path_b}/".startswith(
        f"{path_a}/",
    )
