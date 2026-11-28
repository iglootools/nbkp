"""
Find, at generation time, where the mount-managed volumes without a path are mounted.

A generated script does not manage mounts, and it cannot discover a mountpoint
itself: every path is written into it. A mount-managed volume that omits
``path`` gets its mountpoint from udisks (``/run/media/<user>/<label>``), so the
script uses the mountpoint the volume has now, read as ``nbkp run`` reads it.
If udisks later mounts the drive elsewhere, the script's sentinel check finds no
``.nbkp-vol`` there and reports the sync inactive, so the script must be
generated again.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from nbkp.config import Config, MountConfig, Volume
from nbkp.disks import DeviceProbeError, resolve_effective_path
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded
from nbkp.remote.errors import describe_error, ssh_connection_errors


@dataclass(frozen=True)
class DiscoveredMountpoints:
    """The config with the mountpoints found filled in, and why the others were not."""

    config: Config
    discovered: Mapping[str, str]
    """Volume slug to the mountpoint found for it, now its ``path`` in ``config``."""
    unresolved: Mapping[str, str]
    """Volume slug to why no mountpoint was found, worded to follow "because"."""


def discover_mountpoints(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> DiscoveredMountpoints:
    """
    Fill in the current mountpoint of each mount-managed volume without a path.

    Only the volumes of enabled syncs are probed: a disabled sync is written to the
    script as a comment, so its volumes do not need a path, and probing them could
    mean waiting on a host that nothing else contacts. A volume whose SSH endpoints
    are all at an excluded location is skipped too, since the script reports its
    syncs inactive without reaching it.

    A volume that is not mounted, or whose state cannot be read, keeps no path, and
    ``unresolved`` says why. Generating the script then fails on it as before.
    """
    discovered: dict[str, str] = {}
    unresolved: dict[str, str] = {}
    for volume, mount in _volumes_to_probe(config, resolved_endpoints):
        match _probe(volume, mount, resolved_endpoints, run):
            case str() as path:
                discovered[volume.slug] = path
            case _Unresolved(reason):
                unresolved[volume.slug] = reason
    return DiscoveredMountpoints(
        config=_with_paths(config, discovered),
        discovered=discovered,
        unresolved=unresolved,
    )


@dataclass(frozen=True)
class _Unresolved:
    reason: str


def _probe(
    volume: Volume,
    mount: MountConfig,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> str | _Unresolved:
    try:
        path = resolve_effective_path(volume, mount, resolved_endpoints, run=run)
    except DeviceProbeError as e:
        return _Unresolved(f"its mount state could not be read: {e}")
    except FileNotFoundError as e:
        # A local probe whose tool (lsblk, findmnt) is not installed.
        return _Unresolved(f"{e.filename or 'a probe tool'} is not installed")
    except ssh_connection_errors() as e:
        return _Unresolved(f"its host could not be reached: {describe_error(e)}")
    return path if path is not None else _Unresolved("it is not mounted")


def _volumes_to_probe(
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
) -> list[tuple[Volume, MountConfig]]:
    """List the mount-managed volumes without a path that enabled syncs use."""
    slugs = dict.fromkeys(
        slug
        for sync in config.syncs.values()
        if sync.enabled
        for slug in (
            config.source_endpoint(sync).volume,
            config.destination_endpoint(sync).volume,
        )
    )
    return [
        (volume, mount)
        for slug in slugs
        if (mount := (volume := config.volumes[slug]).mount) is not None
        and volume.path is None
        and not location_excluded(volume, resolved_endpoints)
    ]


def _with_paths(config: Config, paths: Mapping[str, str]) -> Config:
    if not paths:
        return config
    volumes = {
        **config.volumes,
        **{
            slug: config.volumes[slug].model_copy(update={"path": path})
            for slug, path in paths.items()
        },
    }
    return config.model_copy(update={"volumes": volumes})
