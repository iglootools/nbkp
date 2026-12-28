"""
Giving a drive the labels that the config says it has: a script for its host.

It takes root, and keeps a copy of each header that it changes. What else can differ,
such as a filesystem of another type, is not a matter of changing a name.
"""

import shlex
from collections.abc import Iterable

from nbkp.config import DriveConfig, UdisksMountConfig, VolumeSlug
from nbkp.mountengine.comparison import DriveField
from nbkp.mountengine.udisks.device import (
    InnerPartition,
    LogicalVolumeDevice,
    PartitionDevice,
    UuidDevice,
)
from nbkp.shelltemplate import render

BACKUPS = "/var/backups/nbkp"
"""Where the script keeps the headers as they were."""

FIXABLE = frozenset(
    {
        DriveField.PARTITION_LABEL,
        DriveField.ENCRYPTION_LABEL,
        DriveField.FILESYSTEM_LABEL,
    },
)
"""What the script can change."""


def generate_fix_script(volumes: Iterable[tuple[VolumeSlug, UdisksMountConfig]]) -> str:
    """Return the script that labels the drives of *volumes*, all of one host."""
    return render(
        "nbkp.mountengine.udisks",
        "fix-drives.sh.j2",
        backups=BACKUPS,
        volumes=[
            {
                "name": name,
                "drive": mount.drive or DriveConfig(),
                "link": _link(mount),
                "filesystem": _filesystem(mount),
            }
            for name, mount in volumes
        ],
    )


def _link(mount: UdisksMountConfig) -> str:
    if mount.device_uuid is not None:
        return UuidDevice(mount.device_uuid.lower()).path
    return PartitionDevice(mount.partition_uuid or "").path


def _filesystem(mount: UdisksMountConfig) -> str:
    inner = LogicalVolumeDevice.of(mount) or InnerPartition.of(mount)
    if inner is not None:
        return shlex.quote(inner.path)
    return '"$device"' if mount.encryption is None else '$(unlocked "$device")'
