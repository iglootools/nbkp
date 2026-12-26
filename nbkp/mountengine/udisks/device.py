"""
The devices of a volume, by what they are and how they are found.

An encrypted volume has two: the one that holds it, which is unlocked and locked, and
the one that appears once it is unlocked, which is mounted. Each kind has a type of its
own, so that one is not given in place of the other.
"""

from dataclasses import dataclass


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


type VolumeDevice = UuidDevice | PartitionDevice | LoopDevice
"""What holds a volume, encrypted or not: it is unlocked and locked."""

type MountableDevice = VolumeDevice | CleartextDevice
"""What is mounted: the device that holds the volume, or its cleartext device."""
