"""
What preflight suggests: protection that a volume could have, and does not.

A suggestion is no problem. It never keeps a sync from running, nor changes the exit
status of a command, whatever the strictness.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from nbkp.config import (
    Config,
    InPlaceSnapshotEngine,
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
