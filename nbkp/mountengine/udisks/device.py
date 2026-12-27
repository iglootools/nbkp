"""
The devices of a volume, by what they are and how they are found.

An encrypted volume has two: the one that holds it, which is unlocked and locked, and
the one that appears once it is unlocked, which is mounted. Each kind has a type of its
own, so that one is not given in place of the other.
"""

import re
from dataclasses import dataclass
from typing import Self

from nbkp.config import UdisksMountConfig


@dataclass(frozen=True)
class UuidDevice:
    """A device found by the UUID of the LUKS container or the filesystem on it."""

    uuid: str

    @property
    def path(self) -> str:
        """Return the link that udev makes to it."""
        return f"/dev/disk/by-uuid/{self.uuid}"


@dataclass(frozen=True)
class PartitionDevice:
    """A partition found by its own UUID, as what is on it has none."""

    uuid: str

    @property
    def path(self) -> str:
        """Return the link that udev makes to it, in lower case."""
        return f"/dev/disk/by-partuuid/{self.uuid.lower()}"


@dataclass(frozen=True)
class LoopDevice:
    """The device that a disk image is attached to, such as ``/dev/loop0``."""

    path: str


@dataclass(frozen=True)
class CleartextDevice:
    """
    The device that an encrypted volume has once unlocked.

    Its path is ``/dev/mapper/<name>`` or, as udisks reports it right after unlocking,
    ``/dev/dm-<n>``.
    """

    path: str


# "<group>-<name>", with each dash of either doubled. What LVM adds for its own needs
# has one more part, such as "vg-pool-tpool".
_MAPPER_NAME = re.compile(r"((?:[^-]|--)+)-((?:[^-]|--)+)")

# The parts of a thin pool, a cache, a mirror or a RAID volume. LVM reserves these
# names, and opens and closes them with the volume they belong to.
_INTERNAL = re.compile(
    r"_(cdata|cmeta|corig|cvol|imeta|iorig|mimage|mlog|pmspare|rimage|rmeta|tdata"
    r"|tmeta|vdata|vorigin|wcorig)",
)


@dataclass(frozen=True)
class LogicalVolumeDevice:
    """An LVM logical volume in an unlocked volume, or in a disk image."""

    group: str
    name: str

    @classmethod
    def of(cls, mount: UdisksMountConfig) -> Self | None:
        """Return the one that *mount* names, if any."""
        if mount.logical_volume is None:
            return None
        group, name = mount.logical_volume.split("/")
        return cls(group, name)

    @classmethod
    def from_mapper_name(cls, mapper_name: str) -> Self | None:
        """Return the one of that name, ``None`` for what is internal to LVM."""
        match = _MAPPER_NAME.fullmatch(mapper_name)
        if match is None or _INTERNAL.search(match[2]) is not None:
            return None
        return cls(*(part.replace("--", "-") for part in match.groups()))

    @property
    def mapper_name(self) -> str:
        """Return its name in ``/dev/mapper``, as ``lsblk`` prints it."""
        return "-".join(part.replace("-", "--") for part in (self.group, self.name))

    @property
    def path(self) -> str:
        """Return the link that udev makes to it."""
        return f"/dev/mapper/{self.mapper_name}"

    @property
    def label(self) -> str:
        """Return it as the config writes it."""
        return f"{self.group}/{self.name}"


@dataclass(frozen=True)
class InnerPartition:
    """A partition inside an unlocked volume, found by the UUID of its filesystem."""

    uuid: str

    @classmethod
    def of(cls, mount: UdisksMountConfig) -> Self | None:
        """Return the one that *mount* names, if any."""
        return cls(mount.volume_uuid) if mount.volume_uuid is not None else None

    @property
    def device(self) -> UuidDevice:
        """Return it as a device found by its UUID."""
        return UuidDevice(self.uuid)

    @property
    def path(self) -> str:
        """Return the link that udev makes to it."""
        return self.device.path


type VolumeDevice = UuidDevice | PartitionDevice | LoopDevice
"""What holds a volume, encrypted or not: it is unlocked and locked."""

type UnlockedDevice = CleartextDevice | LogicalVolumeDevice | InnerPartition
"""What an encrypted volume has once unlocked: its cleartext device, or one in it."""

type MountableDevice = VolumeDevice | UnlockedDevice
"""What is mounted: the device that holds the volume, or what unlocking it gave."""
