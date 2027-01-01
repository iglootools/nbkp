"""
What a disk is to hold, put together from all the volumes that the config has on it.

A disk image is one too, though it needs no partition when all of it is one volume.

A disk has partitions. One holds a filesystem, or is encrypted, and then holds one, LVM
volumes, or partitions of its own. Each filesystem is a volume of the config.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum, auto

from nbkp.config import (
    DriveConfig,
    EncryptionConfig,
    LuksEncryptionConfig,
    UdisksMountConfig,
    is_full_uuid,
    is_short_uuid,
)
from nbkp.mountengine.udisks.device import (
    LogicalVolumeDevice,
    PartitionDevice,
    UuidDevice,
    VolumeDevice,
)


class CreationProblemKind(StrEnum):
    """Why the config is not enough to create a drive or a disk image."""

    NO_DISK = auto()
    NO_SIZE = auto()
    """It is in a disk image, which has no size of its own to take the rest of."""
    NO_FILESYSTEM = auto()
    UNSUPPORTED_FILESYSTEM = auto()
    NO_UUID = auto()
    NEEDS_PARTITION_UUID = auto()
    """Its filesystem has no full UUID, and no encryption gives it one."""
    NEEDS_SHORT_UUID = auto()
    """It is in an image, and its filesystem can only have a short ID."""
    NEEDS_FILESYSTEM_UUID = auto()
    """It is a partition in an encrypted volume, and its filesystem has no full UUID."""
    PARTITION_UUID_OF_MBR = auto()
    """The partition has a UUID as on an MBR disk, and nbkp creates a GPT."""
    LABEL_TOO_LONG = auto()
    SEVERAL_WITHOUT_SIZE = auto()
    """Only one of the volumes that share a disk can take what the others leave."""
    PARTITION_DIFFERS = auto()
    """Volumes in the same partition describe it differently."""
    UNSUPPORTED_IMAGE = auto()
    """On a Mac, the suffix of the image says none of the kinds that nbkp creates."""
    ENCRYPTED_NOT_APFS = auto()
    """On a Mac, only volumes of APFS can have a passphrase of their own."""
    FSCRYPT_FILESYSTEM = auto()
    """nbkp creates folders for fscrypt on one kind of filesystem."""
    OTHER_VOLUME = auto()
    """Another volume on the disk cannot be created."""


@dataclass(frozen=True)
class CreationProblem:
    """Why a drive cannot be created from its config, with what is at fault."""

    kind: CreationProblemKind
    value: str | None = None
    limit: int | None = None


@dataclass(frozen=True)
class NewVolume:
    """A volume of the config that is to be on a new drive."""

    name: str
    mount: UdisksMountConfig
    owner: str
    """The user of the host that nbkp writes as."""

    @property
    def drive(self) -> DriveConfig:
        """Return what the config says of its drive."""
        return self.mount.drive or DriveConfig()


@dataclass(frozen=True)
class Format:
    """How to make a filesystem."""

    command: str
    label: str
    """The option that gives it a label."""
    max_label: int
    uuid: str | None
    """The option that gives it a UUID, ``None`` when it has no full one."""
    has_owners: bool = True
    short_uuid: str | None = None
    """The command that gives it a short ID once made, when it has no full UUID."""


FORMATS: Mapping[str, Format] = {
    "btrfs": Format("mkfs.btrfs -q", "-L", 255, "-U "),
    "ext4": Format("mkfs.ext4 -q", "-L", 16, "-U "),
    "xfs": Format("mkfs.xfs -q", "-L", 12, "-m uuid="),
    "exfat": Format(
        "mkfs.exfat",
        "-L",
        15,
        None,
        has_owners=False,
        # mkfs.exfat cannot choose it.
        short_uuid="tune.exfat -I",
    ),
}
"""The filesystems that a drive can be created with."""

_MAX_PARTITION_LABEL = 36
_MAX_ENCRYPTION_LABEL = 47


@dataclass(frozen=True)
class PartitionLayout:
    """A partition to create, with one volume, or several when it is encrypted."""

    volumes: tuple[NewVolume, ...]
    """The one without a size is last, as it takes what the others leave."""

    @property
    def name(self) -> str:
        """Return the names of its volumes."""
        return ", ".join(volume.name for volume in self.volumes)

    @property
    def encryption(self) -> EncryptionConfig | None:
        """Return how it is encrypted."""
        return self.volumes[0].mount.encryption

    @property
    def device(self) -> VolumeDevice:
        """Return the partition, by what the config finds it by."""
        return device_of(self.volumes[0].mount)

    @property
    def drive(self) -> DriveConfig:
        """Return what the config says of it."""
        return self.volumes[0].drive

    @property
    def is_shared(self) -> bool:
        """Return whether something in it holds the volumes, even for a single one."""
        return self.volumes[0].mount.inner_volume is not None

    @property
    def volume_group(self) -> str | None:
        """Return the LVM volume group in it."""
        inner = LogicalVolumeDevice.of(self.volumes[0].mount)
        return inner.group if inner is not None else None

    @property
    def size_mib(self) -> int | None:
        """Return its size, ``None`` for what the others leave of the disk."""
        return None if self.is_shared else self.drive.size_mib


# For the partition tables, the header of LUKS, and what LVM keeps for itself.
_IMAGE_OVERHEAD_MIB = 64


@dataclass(frozen=True)
class DiskLayout:
    """All that a disk, or a disk image, is to hold."""

    partitions: tuple[PartitionLayout, ...]
    """The one without a size is last."""

    @property
    def disk(self) -> str:
        """Return the link to the disk."""
        return self.partitions[0].drive.disk or ""

    @property
    def image(self) -> str | None:
        """Return the path of the disk image, ``None`` for a disk."""
        return self.partitions[0].volumes[0].mount.image

    @property
    def is_partitioned(self) -> bool:
        """Return whether it has partitions, as every disk that nbkp creates."""
        return (
            self.image is None
            or len(self.partitions) > 1
            or any(
                p.drive.partition_label is not None
                or p.volumes[0].mount.partition_uuid is not None
                for p in self.partitions
            )
        )

    @property
    def image_size_mib(self) -> int:  # noqa: DC08 -- read by the template
        """Return how large a disk image has to be for all its volumes to fit."""
        sizes = sum(volume.drive.size_mib or 0 for volume in self.volumes)
        is_one_volume = not self.is_partitioned and not self.partitions[0].is_shared
        return sizes if is_one_volume else sizes + _IMAGE_OVERHEAD_MIB

    @property
    def volumes(self) -> tuple[NewVolume, ...]:
        """Return all the volumes on it."""
        return tuple(v for partition in self.partitions for v in partition.volumes)


NO_DEVICE = PartitionDevice("")
"""That of a VeraCrypt volume, or of LVM, which is all that a disk image holds."""


def device_of(mount: UdisksMountConfig) -> VolumeDevice:
    """Return the partition that holds a volume, by what the config finds it by."""
    return (
        UuidDevice(mount.device_uuid)
        if mount.device_uuid is not None
        else PartitionDevice(mount.partition_uuid)
        if mount.partition_uuid is not None
        else NO_DEVICE
    )


def lay_out(volumes: Sequence[NewVolume]) -> DiskLayout | CreationProblem:
    """
    Return the layout of the disk of *volumes*, or why they do not fit together.

    None of them can have a :func:`creation_problem`.
    """
    by_partition = dict[str, list[NewVolume]]()
    for volume in volumes:
        by_partition.setdefault(device_of(volume.mount).path, []).append(volume)
    partitions = [
        PartitionLayout(tuple(sorted(there, key=lambda v: v.drive.size_mib is None)))
        for there in by_partition.values()
    ]
    if len(partitions) > 1 and any(p.device.path == NO_DEVICE.path for p in partitions):
        # On its own, it is found by the image. Next to others, by its partition.
        return CreationProblem(
            CreationProblemKind.NEEDS_PARTITION_UUID,
            "a VeraCrypt volume or LVM",
        )
    for partition in partitions:
        if len({_partition_of(volume) for volume in partition.volumes}) > 1:
            return CreationProblem(
                CreationProblemKind.PARTITION_DIFFERS,
                partition.name,
            )
    for rest in (
        [p.name for p in partitions if p.size_mib is None],
        *([v.name for v in p.volumes if v.drive.size_mib is None] for p in partitions),
    ):
        if len(rest) > 1:
            return CreationProblem(
                CreationProblemKind.SEVERAL_WITHOUT_SIZE,
                ", ".join(rest),
            )
    return DiskLayout(tuple(sorted(partitions, key=lambda p: p.size_mib is None)))


def _partition_of(volume: NewVolume) -> tuple[object, ...]:
    """Return what the config says of the partition that holds *volume*."""
    group = LogicalVolumeDevice.of(volume.mount)
    return (
        volume.mount.encryption,
        volume.drive.partition_label,
        volume.drive.encryption_label,
        # What is directly in it: a filesystem of its own, LVM, or partitions.
        volume.name if volume.mount.inner_volume is None else None,
        group.group if group is not None else None,
    )


def creation_problem(mount: UdisksMountConfig) -> CreationProblem | None:
    """Return why a volume cannot be created from *mount*, ``None`` when it can."""
    drive = mount.drive or DriveConfig()
    format_ = FORMATS.get(drive.filesystem or "")
    has_short_uuid = mount.device_uuid is not None and is_short_uuid(mount.device_uuid)
    match drive:
        case DriveConfig(disk=None) if mount.image is None:
            return CreationProblem(CreationProblemKind.NO_DISK)
        case DriveConfig(filesystem=None):
            return CreationProblem(CreationProblemKind.NO_FILESYSTEM)
        case _ if format_ is None:
            return CreationProblem(
                CreationProblemKind.UNSUPPORTED_FILESYSTEM,
                drive.filesystem,
            )
        case DriveConfig(size=None) if mount.image is not None:
            return CreationProblem(CreationProblemKind.NO_SIZE)
        case _ if (
            mount.image is not None
            and mount.encryption is None
            and mount.logical_volume is None
            and format_.uuid is None
            and not has_short_uuid
        ):
            return CreationProblem(
                CreationProblemKind.NEEDS_SHORT_UUID,
                drive.filesystem,
            )
        case _ if (
            mount.image is None
            and mount.encryption is None
            and format_.uuid is None
            and mount.partition_uuid is None
            and not has_short_uuid
        ):
            return CreationProblem(
                CreationProblemKind.NEEDS_PARTITION_UUID,
                drive.filesystem,
            )
        case _ if not mount.is_set_up:
            return CreationProblem(CreationProblemKind.NO_UUID)
        case _ if mount.volume_uuid is not None and format_.uuid is None:
            return CreationProblem(
                CreationProblemKind.NEEDS_FILESYSTEM_UUID,
                drive.filesystem,
            )
        case _ if mount.partition_uuid is not None and not is_full_uuid(
            mount.partition_uuid,
        ):
            return CreationProblem(
                CreationProblemKind.PARTITION_UUID_OF_MBR,
                mount.partition_uuid,
            )
        case _:
            return label_problem(drive)


def label_problem(drive: DriveConfig) -> CreationProblem | None:
    """Return the first label of *drive* that is too long for where it goes."""
    format_ = FORMATS.get(drive.filesystem or "")
    limits = [
        (drive.partition_label, _MAX_PARTITION_LABEL),
        (drive.encryption_label, _MAX_ENCRYPTION_LABEL),
        *([(drive.filesystem_label, format_.max_label)] if format_ else []),
    ]
    return next(
        (
            CreationProblem(CreationProblemKind.LABEL_TOO_LONG, label, limit)
            for label, limit in limits
            if label is not None and len(label.encode()) > limit
        ),
        None,
    )


def is_quick_to_guess(mount: UdisksMountConfig) -> bool:
    """Return whether the drive would be created with an encryption for tests."""
    return (
        isinstance(mount.encryption, LuksEncryptionConfig)
        and mount.encryption.weak_key_derivation
    )
