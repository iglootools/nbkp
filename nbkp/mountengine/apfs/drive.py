"""
Reading the disks that are plugged into this Mac, and the APFS volumes on them.

``diskutil`` says all of it to a normal user, also of a volume that is locked.
"""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from typing import Any

from nbkp.config import ApfsMountConfig, Volume
from nbkp.mountengine.attached import AttachedDisk, Lineage
from nbkp.mountengine.comparison import BlockDevice
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.macos import (
    RunFn,
    bind_run,
    is_encrypted,
    read_info,
    read_plist,
)
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints

APFS = "apfs"
"""What ``diskutil`` calls the filesystem of an APFS volume."""

_LIST = ("diskutil", "list", "-plist")

type _Raw = Mapping[str, Any]
"""A disk, a partition or a volume, as ``diskutil list`` describes it."""


def list_disks(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> list[AttachedDisk]:
    """
    Return the disks of the Mac that *volume* is on, without the disk images.

    Raises :class:`DeviceProbeError` when they cannot be read.
    """
    read = bind_run(volume, resolved_endpoints, run)
    # An APFS container is a disk of its own to macOS, and not a physical one.
    containers = [d for d in _read_list(read) if d.get("APFSPhysicalStores")]
    return [_read_disk(raw, containers, read) for raw in _read_list(read, "physical")]


def volumes_on(disk: AttachedDisk) -> tuple[BlockDevice, ...]:
    """Return the APFS volumes of *disk*."""
    return tuple(d[-1] for d in disk.devices if d[-1].filesystem == APFS)


def holds_volume(device: BlockDevice, mount: ApfsMountConfig) -> bool:
    """Return whether *device* has the UUID that *mount* is found by."""
    return (
        device.uuid is not None
        and mount.volume_uuid is not None
        and device.uuid.lower() == mount.volume_uuid.lower()
    )


def _read_list(run: RunFn, *which: str) -> list[_Raw]:
    listed = read_plist([*_LIST, *which], run)
    if listed.get("Error"):
        raise DeviceProbeError(
            " ".join(_LIST[:2]),
            1,
            str(listed.get("ErrorMessage", "")),
        )
    disks: list[_Raw] = listed.get("AllDisksAndPartitions", [])
    return disks


def _read_disk(raw: _Raw, containers: Sequence[_Raw], run: RunFn) -> AttachedDisk:
    disk = _with_info(_device(raw, "disk"), run)
    listed = AttachedDisk((), ((disk,), *_lineages(disk, raw, containers)))
    # A Mac has a dozen volumes of its own, and nobody asks what they hold.
    return (
        listed
        if listed.holds_system
        else replace(
            listed,
            devices=(
                (disk,),
                *((*d[:-1], _with_info(d[-1], run)) for d in listed.devices[1:]),
            ),
        )
    )


def _lineages(
    disk: BlockDevice,
    raw: _Raw,
    containers: Sequence[_Raw],
) -> Iterator[Lineage]:
    """Yield what is on *disk*: a container gives its volumes, not its partition."""
    yield from ((disk, volume) for volume in _volumes_in(disk.name, containers))
    for partition in raw.get("Partitions", []):
        volumes = _volumes_in(partition["DeviceIdentifier"], containers)
        yield from ((disk, d) for d in volumes or [_device(partition, "part")])


def _volumes_in(store: str, containers: Sequence[_Raw]) -> list[BlockDevice]:
    """Return the APFS volumes of the container that is on the device *store*."""
    return [
        replace(_device(volume, "volume"), filesystem=APFS)
        for container in containers
        if any(s["DeviceIdentifier"] == store for s in container["APFSPhysicalStores"])
        for volume in container.get("APFSVolumes", [])
    ]


def _device(raw: _Raw, kind: str) -> BlockDevice:
    name = raw["DeviceIdentifier"]
    return BlockDevice(
        name=name,
        path=f"/dev/{name}",
        type=kind,
        uuid=raw.get("VolumeUUID"),
        label=raw.get("VolumeName") or None,
        partition_uuid=raw.get("DiskUUID") if kind == "part" else None,
        size=raw.get("Size"),
        mountpoint=raw.get("MountPoint") or None,
    )


def _with_info(device: BlockDevice, run: RunFn) -> BlockDevice:
    """Return *device* with what only ``diskutil info`` says of it."""
    info = read_info(device.name, run)
    return replace(
        device,
        filesystem=device.filesystem or info.get("FilesystemType") or None,
        encrypted=is_encrypted(info),
        model=(info.get("MediaName") or None) if device.type == "disk" else None,
    )
