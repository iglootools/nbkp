"""The drives to break: how they are laid out, and what they are plugged in to."""

import uuid
from enum import StrEnum, auto

from nbkp.config import (
    CredentialId,
    DriveConfig,
    LuksEncryptionConfig,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    VolumeSlug,
)
from nbkp.disks import UdisksFeature, generate_polkit_rules

DRIVE = VolumeSlug("chaos-drive")
"""The volume, the disk and the labels all have its name."""

PASSPHRASE = "twenty characters or more"  # noqa: S105 -- of throwaway drives
"""As long as VeraCrypt wants it with a low PIM, which makes it fast."""
PASSPHRASE_ID = CredentialId("passphrase")


class HostKind(StrEnum):
    """What the drive is plugged in to."""

    DOCKER = auto()
    VM = auto()


class Layout(StrEnum):
    """
    What the disk has between its partition and the filesystem.

    Each one is valid, and has to work.
    """

    PLAIN = "plain"
    LUKS = "luks"
    LUKS_LVM = "luks-lvm"
    LUKS_PARTITIONS = "luks-partitions"
    VERACRYPT = "veracrypt"
    VERACRYPT_LVM = "veracrypt-lvm"
    VERACRYPT_PARTITIONS = "veracrypt-partitions"

    @property
    def is_encrypted(self) -> bool:
        """Whether it takes a passphrase to open the drive."""
        return self is not Layout.PLAIN

    @property
    def needs_own_kernel(self) -> bool:
        """
        Whether a container cannot have it.

        Containers share the kernel's LVM and partitions, and the kernel of Docker
        Desktop does not unlock VeraCrypt volumes.
        """
        return self not in {Layout.PLAIN, Layout.LUKS}


_WITH_LVM = frozenset({Layout.LUKS_LVM, Layout.VERACRYPT_LVM})
_WITH_PARTITIONS = frozenset({Layout.LUKS_PARTITIONS, Layout.VERACRYPT_PARTITIONS})
_WITH_VERACRYPT = frozenset(
    {Layout.VERACRYPT, Layout.VERACRYPT_LVM, Layout.VERACRYPT_PARTITIONS},
)

# Always the same, as the polkit rule of the host names it.
_LUKS_WITH_PARTITIONS = "70617274-0000-4000-8000-000000000010"


def polkit_rules() -> str:
    """Return the rules of a host that has any of the layouts."""
    digits = _LUKS_WITH_PARTITIONS.replace("-", "")
    return generate_polkit_rules(
        {"testuser": list(UdisksFeature)},
        ["CRYPT-TCRYPT-", f"CRYPT-LUKS2-{digits}-"],
    )


def mount_of(layout: Layout, disk: str) -> UdisksMountConfig:
    """Return the settings of a new drive on *disk*."""
    veracrypt = layout in _WITH_VERACRYPT
    if veracrypt:
        encryption = VeraCryptEncryptionConfig(passphrase_id=PASSPHRASE_ID, pim=1)
    elif layout.is_encrypted:
        encryption = LuksEncryptionConfig(
            passphrase_id=PASSPHRASE_ID,
            # Every run unlocks the drive.
            weak_key_derivation=True,
        )
    else:
        encryption = None
    new = str(uuid.uuid4())
    device_uuid = _LUKS_WITH_PARTITIONS if layout is Layout.LUKS_PARTITIONS else new
    return UdisksMountConfig(
        device_uuid=None if veracrypt else device_uuid,
        # A VeraCrypt volume has no UUID.
        partition_uuid=new if veracrypt else None,
        encryption=encryption,
        logical_volume=f"{DRIVE}/backups" if layout in _WITH_LVM else None,
        volume_uuid=str(uuid.uuid4()) if layout in _WITH_PARTITIONS else None,
        drive=DriveConfig(
            disk=disk,
            partition_label=DRIVE,
            encryption_label=(
                f"{DRIVE}-luks" if layout.is_encrypted and not veracrypt else None
            ),
            filesystem="btrfs",
            filesystem_label=f"{DRIVE}-{uuid.uuid4().hex[:8]}",
        ),
    )
