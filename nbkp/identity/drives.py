"""What tells a person which drive a volume is on, for them to say that it is right."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace

from nbkp.config import SshEndpointSlug, Volume
from nbkp.disks import disks_of_host, host_of
from nbkp.identity.look import (
    Surroundings,
    VolumeDrive,
    VolumeLook,
    VolumeLookKind,
    look_at_volumes,
)
from nbkp.identity.script import FOLDERS_SHOWN, describe_script
from nbkp.mountengine.attached import AttachedDisk, Lineage
from nbkp.remote.errors import ssh_connection_errors

_SHOWN = frozenset({VolumeLookKind.READY, VolumeLookKind.ON_SYSTEM_DISK})
"""Where there is something at the path, for a person to recognize."""


@dataclass(frozen=True)
class _Path:
    """What ``describe-volume.sh`` says of a path."""

    location: str
    """The device, then the mountpoint."""
    size: int
    free: int
    folders: tuple[str, ...]


def look_closely(around: Surroundings) -> Iterator[VolumeLook]:
    """Yield what :func:`look_at_volumes` does, with the drive of each volume."""
    return with_drives(look_at_volumes(around), around)


def with_drives(
    looks: Iterable[VolumeLook],
    around: Surroundings,
) -> Iterator[VolumeLook]:
    """Yield each of *looks* with its drive. The disks of a host are read once."""
    by_host = dict[SshEndpointSlug, tuple[AttachedDisk, ...]]()
    for look in looks:
        volume = around.config.volumes[look.volume_slug]
        found = (
            _read_path(volume, look.path, around)
            if look.kind in _SHOWN and look.path is not None
            else None
        )
        if found is None:
            yield look
            continue
        host = host_of(volume, around.resolved)
        if host not in by_host:
            by_host[host] = disks_of_host(
                volume,
                around.resolved,
                platform=around.platform,
                run=around.run,
            )
        yield replace(look, drive=_describe(found, by_host[host]))


def _read_path(volume: Volume, path: str, around: Surroundings) -> _Path | None:
    """Return what is at *path*, ``None`` when it cannot be read: it is only shown."""
    command = ["sh", "-c", describe_script(), "sh", path]
    try:
        done = around.run(command, volume, around.resolved, idempotent=True)
    except ssh_connection_errors():
        return None
    match done.returncode, done.stdout.splitlines():
        case 0, [location, space, *folders]:
            size, free = (int(part) * 1024 for part in space.split())
            return _Path(location, size, free, tuple(folders))
        case _:
            return None


def _describe(found: _Path, disks: Iterable[AttachedDisk]) -> VolumeDrive:
    lineage: Lineage = next(
        (
            devices
            for disk in disks
            for devices in disk.devices
            if found.location.startswith(f"{devices[-1].path} ")
        ),
        (),
    )
    return VolumeDrive(
        location=found.location,
        devices=lineage,
        size=found.size,
        free=found.free,
        folders=found.folders[:FOLDERS_SHOWN],
        has_more_folders=len(found.folders) > FOLDERS_SHOWN,
    )
