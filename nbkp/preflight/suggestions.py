"""
What preflight suggests: protection that a volume could have, and does not.

A suggestion is no problem. It never keeps a sync from running, nor changes the exit
status of a command, whatever the strictness.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from nbkp.config import (
    Config,
    InPlaceSnapshotEngine,
    InPlaceSnapshotsEndpoint,
    SnapshotEngine,
    SyncEndpointSlug,
    VolumeSlug,
)
from nbkp.preflight.status.volume import VolumeCapabilities, VolumeStatus


@dataclass(frozen=True)
class InPlaceSnapshotsSuggestion:
    """A volume whose filesystem can snapshot folders that have no snapshots."""

    volume: VolumeSlug
    filesystem: str
    engines: tuple[InPlaceSnapshotEngine, ...]
    """Those that work there, the one with the most guarantees first."""
    endpoints: tuple[SyncEndpointSlug, ...]
    """The sync endpoints that would have snapshots."""


@dataclass(frozen=True)
class StrongerEngineSuggestion:
    """Snapshots on a volume whose filesystem has an engine with more guarantees."""

    volume: VolumeSlug
    filesystem: str
    engine: SnapshotEngine
    """The one that takes them now."""
    stronger: InPlaceSnapshotEngine
    in_place: bool
    """Whether they are in-place snapshots, or those of what syncs write."""
    endpoints: tuple[SyncEndpointSlug, ...]
    """The sync endpoints whose snapshots they are."""


type Suggestion = InPlaceSnapshotsSuggestion | StrongerEngineSuggestion


def find_suggestions(
    config: Config,
    volumes: Mapping[VolumeSlug, VolumeStatus],
) -> list[Suggestion]:
    """Return all that preflight suggests, no snapshots at all first."""
    return [
        *suggest_in_place_snapshots(config, volumes),
        *suggest_stronger_engines(config, volumes),
    ]


def supported_in_place_engines(
    capabilities: VolumeCapabilities | None,
) -> tuple[InPlaceSnapshotEngine, ...]:
    """Return the engines that work on a filesystem, the atomic one first."""
    match capabilities:
        case VolumeCapabilities(filesystem_type="zfs"):
            return ("zfs",)
        case VolumeCapabilities(is_btrfs_filesystem=True):
            return ("btrfs", "reflink")
        case VolumeCapabilities(reflink_supported=True):
            return ("reflink",)
        case _:
            return ()


def suggest_in_place_snapshots(
    config: Config,
    volumes: Mapping[VolumeSlug, VolumeStatus],
) -> list[InPlaceSnapshotsSuggestion]:
    """
    Return the volumes that could protect their folders, and do not.

    Only those that preflight could look at. A sync endpoint with ``in-place-snapshots:
    false`` is left out, as its user decided.
    """
    unprotected = config.endpoints_without_snapshots()
    return [
        InPlaceSnapshotsSuggestion(
            volume=slug,
            filesystem=capabilities.filesystem_type or "",
            engines=engines,
            endpoints=on_volume,
        )
        for slug, status in volumes.items()
        if status.active
        and status.diagnostics is not None
        and (capabilities := status.diagnostics.capabilities) is not None
        and (engines := supported_in_place_engines(capabilities))
        and (on_volume := tuple(ep.slug for ep in unprotected if ep.volume == slug))
    ]


def suggest_stronger_engines(
    config: Config,
    volumes: Mapping[VolumeSlug, VolumeStatus],
) -> list[StrongerEngineSuggestion]:
    """
    Return the snapshots that another engine of their filesystem would take better.

    Only on the volumes that preflight could look at, and for what an enabled sync
    uses. ``suggest-stronger-engine: false`` leaves an endpoint out.
    """
    grouped: dict[
        tuple[VolumeSlug, SnapshotEngine, bool],
        list[SyncEndpointSlug],
    ] = {}
    for volume, engine, in_place, slug in _snapshots_in_use(config):
        grouped.setdefault((volume, engine, in_place), []).append(slug)
    return [
        StrongerEngineSuggestion(
            volume=volume,
            filesystem=capabilities.filesystem_type or "",
            engine=engine,
            stronger=stronger,
            in_place=in_place,
            endpoints=tuple(slugs),
        )
        for (volume, engine, in_place), slugs in grouped.items()
        if (status := volumes.get(volume)) is not None
        and status.active
        and status.diagnostics is not None
        and (capabilities := status.diagnostics.capabilities) is not None
        and (stronger := _stronger_engine(engine, capabilities)) is not None
    ]


def _snapshots_in_use(
    config: Config,
) -> Iterator[tuple[VolumeSlug, SnapshotEngine, bool, SyncEndpointSlug]]:
    """Yield the volume, engine, whether in place, and endpoint of each history."""
    written = {sync.destination for sync in config.syncs.values() if sync.enabled}
    for slug, endpoint in config.sync_endpoints.items():
        if (
            slug in written
            and endpoint.snapshots is not None
            and endpoint.snapshots.suggest_stronger_engine
            # Below, by the name of the folder that the config has.
            and not isinstance(endpoint, InPlaceSnapshotsEndpoint)
        ):
            yield endpoint.volume, endpoint.snapshots.engine, False, slug
    for snapshots in config.in_place_snapshots():
        if snapshots.enabled and snapshots.settings.suggest_stronger_engine:
            source = snapshots.source
            yield source.volume, snapshots.settings.engine, True, source.slug


def _stronger_engine(
    engine: SnapshotEngine,
    capabilities: VolumeCapabilities,
) -> InPlaceSnapshotEngine | None:
    """
    Return the best engine of a filesystem, when it is not *engine*.

    ``None`` too when *engine* does not work there: that is an error, with its own fix.
    """
    match supported_in_place_engines(capabilities):
        case (best, *others) if engine in others or engine == "hard-link":
            return best
        case _:
            return None
