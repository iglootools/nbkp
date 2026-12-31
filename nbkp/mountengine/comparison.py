"""What comparing a volume with the config comes to, whichever engine mounts it."""

from dataclasses import dataclass
from enum import StrEnum, auto


class DriveField(StrEnum):
    """Something the config says of a drive, a disk image or an encrypted folder."""

    DEVICE_UUID = auto()
    PARTITION_UUID = auto()
    IMAGE = auto()
    FOLDER = auto()
    DISK = auto()
    PARTITION_LABEL = auto()
    SIZE = auto()
    ENCRYPTION = auto()
    ENCRYPTION_LABEL = auto()
    FILESYSTEM = auto()
    FILESYSTEM_LABEL = auto()
    VOLUME_UUID = auto()
    VOLUME_ENCRYPTION = auto()
    """That of a volume in a disk image, which can be encrypted as well."""


class CheckOutcome(StrEnum):
    """How what the config says compares with the drive."""

    OK = auto()
    MISMATCH = auto()
    NOT_CHECKED = auto()


class NotCheckedReason(StrEnum):
    """Why something could not be compared."""

    LOCKED = auto()
    """It is inside the encrypted volume, which is locked."""
    NOT_VISIBLE = auto()
    """The volume is unlocked, and what it should hold does not show."""
    NOT_RECOGNIZABLE = auto()
    """A VeraCrypt volume looks like random data."""


@dataclass(frozen=True)
class BlockDevice:
    """A disk, a partition, or what is opened from one, as its host shows it."""

    name: str
    path: str
    type: str
    filesystem: str | None = None
    uuid: str | None = None
    label: str | None = None
    partition_label: str | None = None
    partition_uuid: str | None = None
    size: int | None = None
    """In bytes."""
    encrypted: bool = False
    """Whether it is an encrypted APFS volume. LUKS shows as a filesystem instead."""
    model: str | None = None
    """What a disk says it is. Only read to list the disks."""
    mountpoint: str | None = None
    """Only read to list the disks."""


@dataclass(frozen=True)
class FieldCheck:
    """One thing the config says of a drive, and what the drive says."""

    field: DriveField
    outcome: CheckOutcome
    expected: str | None = None
    found: str | None = None
    reason: NotCheckedReason | None = None
    """Why it was not checked."""
    links: tuple[str, ...] = ()
    """The lasting links to the disk the volume is on, when that is not the expected
    one."""
    contents: tuple[BlockDevice, ...] | None = None
    """What the expected disk holds, when the UUID is not on it. Empty for a disk with
    nothing that is recognized."""


def same(field: DriveField, expected: str, found: str | None) -> FieldCheck:
    """Return the check of *field*, for which the drive has to say the same."""
    outcome = CheckOutcome.OK if found == expected else CheckOutcome.MISMATCH
    return FieldCheck(field, outcome, expected, found)
