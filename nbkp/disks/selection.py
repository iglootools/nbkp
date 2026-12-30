"""
Which mount-managed volumes a command acts on, and the name each is shown by.

The one selection the mount lifecycle, its dry-run plan and ``disks status``
share, so they cannot drift.
"""

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    VolumeSlug,
)
from nbkp.disks.mount_order import ManagedVolume, in_mount_order
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded


def lifecycle_volumes(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    names: list[VolumeSlug] | None = None,
    *,
    mounting: bool = True,
    mounted: Config | None = None,
) -> list[ManagedVolume]:
    """
    Return the mount-managed volumes a mount (or umount) acts on, in that order.

    A disk image comes after the volume it is known to be on, whatever the order of the
    config, and umount walks the mount order backwards. *mounted* is the
    config with the mountpoints found on the hosts filled in, for the images that are on
    a volume without a ``path``.

    The one selection shared by the lifecycle, its dry-run plan and ``disks status``,
    so they cannot drift.
    A remote volume excluded by location has no endpoint to reach it through,
    so it is left out, as endpoint resolution promises.
    """
    volumes = [
        (slug, vol, vol.mount)
        for slug in in_mount_order((mounted or config).volumes)
        for vol in [config.volumes[slug]]
        if vol.mount is not None
        and (names is None or slug in names)
        and not location_excluded(vol, resolved_endpoints)
    ]
    return volumes if mounting else list(reversed(volumes))


def mount_count(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    names: list[VolumeSlug] | None = None,
) -> int:
    """Return how many volumes a mount acts on, for progress display."""
    return len(lifecycle_volumes(config, resolved_endpoints, names))


def format_volume_name(vol: LocalVolume | RemoteVolume) -> str:
    """Return a volume's display name: ``ssh-endpoint:slug``, or ``slug`` if local."""
    return (
        f"{vol.ssh_endpoint}:{vol.slug}" if isinstance(vol, RemoteVolume) else vol.slug
    )
