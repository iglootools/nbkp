"""
Which mount-managed volumes a command acts on, and the name each is shown by.

The one selection the mount lifecycle, its dry-run plan and ``disks status``
share, so they cannot drift.
"""

from nbkp.config import (
    Config,
    LocalVolume,
    MountConfig,
    RemoteVolume,
    Volume,
)
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded


def lifecycle_volumes(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    names: list[str] | None = None,
    *,
    mounting: bool = True,
) -> list[tuple[str, Volume, MountConfig]]:
    """
    Return the mount-managed volumes a mount (or umount) acts on, in that order.

    Umount walks the mount order backwards. The one selection shared by the
    lifecycle, its dry-run plan and ``disks status``, so they cannot drift.
    A remote volume excluded by location has no endpoint to reach it through,
    so it is left out, as endpoint resolution promises.
    """
    volumes = [
        (slug, vol, vol.mount)
        for slug, vol in config.volumes.items()
        if vol.mount is not None
        and (names is None or slug in names)
        and not location_excluded(vol, resolved_endpoints)
    ]
    return volumes if mounting else list(reversed(volumes))


def unknown_volume_names(config: Config, names: list[str] | None) -> list[str]:
    """
    Names passed via ``--volume`` that match no volume in *config*.

    Validated up front so that a typo fails loudly instead of silently
    matching nothing and reporting success.
    """
    return [name for name in names or [] if name not in config.volumes]


def mount_count(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    names: list[str] | None = None,
) -> int:
    """Return how many volumes a mount acts on, for progress display."""
    return len(lifecycle_volumes(config, resolved_endpoints, names))


def format_volume_name(vol: LocalVolume | RemoteVolume) -> str:
    """Return a volume's display name: ``ssh-endpoint:slug``, or ``slug`` if local."""
    return (
        f"{vol.ssh_endpoint}:{vol.slug}" if isinstance(vol, RemoteVolume) else vol.slug
    )
