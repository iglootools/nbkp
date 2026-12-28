"""
The checks of :mod:`nbkp.mountengine.udisks.drive` as a shell script.

It is a second opinion: it runs on the host without nbkp, with nothing but the standard
tools, and with sudo it reads the drives rather than what udev remembers of them.
"""

import shlex
from collections.abc import Iterable

from nbkp.config import DriveConfig, UdisksMountConfig, VolumeSlug
from nbkp.mountengine.udisks.device import (
    InnerPartition,
    LogicalVolumeDevice,
    PartitionDevice,
    UuidDevice,
)
from nbkp.mountengine.udisks.drive import LUKS, MIB, SIZE_TOLERANCE
from nbkp.shelltemplate import render


def generate_check_script(
    volumes: Iterable[tuple[VolumeSlug, UdisksMountConfig]],
) -> str:
    """Return the script that checks the drives of *volumes*, all of one host."""
    return render(
        "nbkp.mountengine.udisks",
        "check-drives.sh.j2",
        size_tolerance=SIZE_TOLERANCE,
        mib=MIB,
        luks=LUKS,
        volumes=[_volume(name, mount) for name, mount in volumes],
    )


def _volume(name: VolumeSlug, mount: UdisksMountConfig) -> dict[str, object]:
    drive = mount.drive or DriveConfig()
    return {
        "name": name,
        "mount": mount,
        "drive": drive,
        "holder": _holder(mount),
        "filesystem": _filesystem(mount),
        "checks_filesystem": drive.filesystem is not None
        or drive.filesystem_label is not None
        or (drive.size is not None and mount.inner_volume is not None),
    }


def _holder(mount: UdisksMountConfig) -> str:
    """Return what holds the volume, for the shell."""
    if mount.device_uuid is not None:
        return shlex.quote(UuidDevice(mount.device_uuid.lower()).path)
    if mount.partition_uuid is not None:
        return shlex.quote(PartitionDevice(mount.partition_uuid).path)
    # An image that is a VeraCrypt volume, or LVM, as a whole.
    return "$loop"


def _filesystem(mount: UdisksMountConfig) -> str:
    """Return where the filesystem is, for the shell."""
    inner = LogicalVolumeDevice.of(mount) or InnerPartition.of(mount)
    if inner is not None:
        return shlex.quote(inner.path)
    return "$device" if mount.encryption is None else '$(unlocked "$device")'
