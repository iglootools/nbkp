"""The config models of a local or remote volume, its mount and encryption."""

import re
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, field_validator, model_validator

from nbkp.config.protocol.base import ConfigModel
from nbkp.config.protocol.credentials import CredentialId
from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.in_place_snapshots import VolumeInPlaceSnapshotsConfig
from nbkp.config.protocol.slugs import SLUG_RULE, SshEndpointSlug, VolumeSlug

_PIM = (
    "The PIM the volume was created with. Omit it when none was given: VeraCrypt then"
    " used its default."
)


class LuksEncryptionConfig(ConfigModel):
    """
    LUKS encryption of a volume.

    ``type`` tells it from the other kinds of encryption.
    """

    type: Literal["luks"] = Field(
        default="luks",
        description="Encryption backend",
    )
    passphrase_id: CredentialId = Field(
        ...,
        min_length=1,
        description="Credential lookup key for the passphrase",
    )
    weak_key_derivation: bool = Field(
        default=False,
        description=(
            "Make ``nbkp disks create-script`` encrypt the drive so that it unlocks at"
            " once, which also makes its passphrase far easier to guess. For tests,"
            " not for drives that hold anything of value."
        ),
    )


# The largest that VeraCrypt accepts.
_MAX_PIM = 2147468


class VeraCryptEncryptionConfig(ConfigModel):
    """VeraCrypt encryption of a volume that udisks mounts."""

    type: Literal["veracrypt"] = Field(
        default="veracrypt",
        description="Encryption backend",
    )
    passphrase_id: CredentialId = Field(
        ...,
        min_length=1,
        description="Credential lookup key for the password",
    )
    pim: int | None = Field(default=None, ge=1, le=_MAX_PIM, description=_PIM)


EncryptionConfig = Annotated[
    LuksEncryptionConfig | VeraCryptEncryptionConfig,
    Field(discriminator="type"),
]


class UmountPolicy(StrEnum):
    """What a command that mounted a volume does with it when it is done."""

    RESTORE = auto()
    """Leave it as it was found: undo only what nbkp did."""
    ALWAYS = auto()
    """Unmount and lock it, whoever mounted it."""
    NEVER = auto()
    """Leave it mounted."""


_UUID_PATTERN = (
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
    r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

# A UUID on a GPT disk, and the disk's id and the partition's number on an MBR one.
_PARTITION_UUID_PATTERN = rf"({_UUID_PATTERN}|^[0-9a-fA-F]{{8}}-[0-9a-fA-F]{{2}}$)"


_SHORT_UUID_PATTERN = r"^[0-9a-fA-F]{4}-[0-9a-fA-F]{4}$"
_DEVICE_UUID_PATTERN = rf"({_UUID_PATTERN}|{_SHORT_UUID_PATTERN})"


def is_full_uuid(value: str) -> bool:
    """Return whether *value* is a full UUID, unlike the short ID of exFAT."""
    return re.match(_UUID_PATTERN, value) is not None


def is_short_uuid(value: str) -> bool:
    """Return whether *value* is a short ID, as exFAT has: ``1234-ABCD``."""
    return re.match(_SHORT_UUID_PATTERN, value) is not None


def is_partition_uuid(value: str) -> bool:
    """Return whether *value* can be a ``partition-uuid``."""
    return re.match(_PARTITION_UUID_PATTERN, value) is not None


# As LVM allows them.
_LVM_NAME = r"[a-zA-Z0-9+_.][a-zA-Z0-9+_.-]*"
_LOGICAL_VOLUME_PATTERN = rf"^{_LVM_NAME}/{_LVM_NAME}$"


_ON_VOLUME = (
    "Slug of the volume that the disk image is on. nbkp can tell from `image` when that"
    " volume has a `path`, and finds out while mounting otherwise. It is only needed"
    " when that volume has none, for `nbkp disks mount --mount-deps` and"
    " `nbkp snapshots create` to know what to mount."
)


def _expand_image(v: str) -> str:
    image = Path(v).expanduser()
    if not image.is_absolute():
        raise config_error(ConfigValidationErrorKind.RELATIVE_PATH, path=v)
    return str(image)


# The path of an image on this machine.
_LocalImage = Annotated[str, AfterValidator(_expand_image)]


class BaseMountConfig(ConfigModel):
    """
    What the mount config of every engine has.

    When a volume has one, nbkp manages its mount lifecycle:
    detect → (unlock if encrypted) → mount → backup → umount → (lock).
    The last two depend on ``umount``.
    """

    umount: UmountPolicy = Field(
        default=UmountPolicy.RESTORE,
        description=(
            "What to do with the volume after a run."
            " `restore` leaves it as it was found: nbkp unmounts it only if it"
            " mounted it, and locks it only if it unlocked it."
            " `always` unmounts and locks it, whoever mounted it."
            " `never` leaves it mounted. `--umount` overrides it."
        ),
    )


def _require_absolute_disk(v: str) -> str:
    if not v.startswith("/"):
        raise config_error(ConfigValidationErrorKind.RELATIVE_DISK, disk=v)
    return v


_SIZE_PATTERN = r"^[1-9][0-9]*(MiB|GiB|TiB)$"


def _mib(size: str | None) -> int | None:
    if size is None:
        return None
    factors = {"MiB": 1, "GiB": 1024, "TiB": 1024 * 1024}
    return int(size[:-3]) * factors[size[-3:]]


class DriveConfig(ConfigModel):
    """
    What a drive is expected to be, for ``disks check`` to compare it with.

    Every field is optional, and every one that is given is checked.
    """

    disk: Annotated[str, AfterValidator(_require_absolute_disk)] | None = Field(
        default=None,
        description=(
            "The whole disk that holds the volume, by a link that stays the same,"
            " such as ``/dev/disk/by-id/usb-Seagate_Expansion_NAA1234-0:0``."
        ),
    )
    partition_label: str | None = Field(
        default=None,
        min_length=1,
        description="Name of the partition, in the GPT of the disk.",
    )
    encryption_label: str | None = Field(
        default=None,
        min_length=1,
        description="Label of the LUKS container. For LUKS volumes only.",
    )
    filesystem: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Type of the filesystem, as ``lsblk`` names it: ``btrfs``, ``ext4``,"
            " ``xfs``, ``exfat``."
        ),
    )
    filesystem_label: str | None = Field(
        default=None,
        min_length=1,
        description="Label of the filesystem.",
    )

    size: str | None = Field(
        default=None,
        pattern=_SIZE_PATTERN,
        description=(
            "Size of what holds this volume alone, such as ``500GiB``: its partition,"
            " its logical volume, or its partition in the encrypted volume."
            " ``nbkp disks create-script`` gives it the rest of the disk without one,"
            " so of the volumes that share a disk, only one can leave it out. To create"
            " a disk image, each of its volumes needs one."
        ),
    )

    @property
    def size_mib(self) -> int | None:
        """Return the size in MiB."""
        return _mib(self.size)

    @property
    def locates(self) -> bool:
        """Return whether it says enough to look for a drive whose UUID is unknown."""
        return any(
            (
                self.disk,
                self.partition_label,
                self.encryption_label,
                self.filesystem_label,
            ),
        )


class UdisksMountConfig(BaseMountConfig):
    """A drive or a disk image of a Linux host, mounted through udisks2."""

    engine: Literal["udisks"] = Field(
        default="udisks",
        description="Mounts a drive or a disk image of a Linux host through udisks2",
    )
    device_uuid: str | None = Field(
        default=None,
        min_length=1,
        pattern=_DEVICE_UUID_PATTERN,
        description=(
            "Device UUID for drive detection (from ``/dev/disk/by-uuid/``)."
            " For encrypted volumes: the LUKS container UUID (from crypttab/blkid);"
            " the unlocked device is named ``luks-<uuid>`` by udisks unless the"
            " LUKS2 header carries a label or a crypttab entry overrides it"
            " (nbkp discovers the actual name either way)."
            " For unencrypted volumes: the filesystem UUID (from fstab/blkid)."
            " That of exFAT is short, such as ``1234-ABCD``, and is only accepted with"
            " ``filesystem: exfat`` under `drive`."
            " VeraCrypt volumes, and LVM in a disk image without encryption, have"
            " none. It can be left out until the drive is set up, when `drive` says"
            " which one it is: `nbkp disks detect` then finds it."
        ),
    )
    partition_uuid: str | None = Field(
        default=None,
        pattern=_PARTITION_UUID_PATTERN,
        description=(
            "UUID of the partition that is a VeraCrypt volume (from"
            " ``/dev/disk/by-partuuid/``), on a drive or in the disk image `image`."
            " Also of the one that holds LVM in an image without encryption, and of a"
            " partition of a drive without encryption whose filesystem has no full"
            " UUID, such as exFAT. For these only."
        ),
    )
    image: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Absolute path to the disk image that holds the volume, on its host."
            " nbkp attaches it before mounting. `device-uuid` is then the UUID of"
            " what the image holds, or of what one of its partitions does."
            " Omit for a drive."
        ),
    )
    on_volume: VolumeSlug | None = Field(default=None, description=_ON_VOLUME)
    encryption: EncryptionConfig | None = Field(
        default=None,
        description="Encryption config. Omit for unencrypted volumes.",
    )

    logical_volume: str | None = Field(
        default=None,
        pattern=_LOGICAL_VOLUME_PATTERN,
        description=(
            "The LVM logical volume to mount, as `<volume group>/<logical volume>`,"
            " when the encrypted volume or the disk image holds LVM. Several volumes"
            " can name the same one, each with its own logical volume."
        ),
    )

    volume_uuid: str | None = Field(
        default=None,
        pattern=_UUID_PATTERN,
        description=(
            "UUID of the filesystem to mount, when the encrypted volume holds"
            " partitions of its own. Several volumes can name the same encrypted one,"
            " each with its own filesystem."
        ),
    )

    drive: DriveConfig | None = Field(
        default=None,
        description=(
            "What the drive or the disk image is expected to be. ``nbkp disks check``"
            " compares it with what is there. An image has no ``disk``."
        ),
    )

    @field_validator("encryption", mode="before")
    @classmethod
    def _require_encryption_type(cls, v: object) -> object:
        # pydantic would say that it cannot extract a tag.
        if isinstance(v, dict) and "type" not in v:
            raise config_error(ConfigValidationErrorKind.ENCRYPTION_TYPE_REQUIRED)
        return v

    @field_validator("device_uuid", "volume_uuid")
    @classmethod
    def _spell_as_udev(cls, v: str | None) -> str | None:
        # The links in /dev/disk/by-uuid are told apart by case. Those of short IDs are
        # in upper case, and the others in lower case.
        if v is None:
            return None
        return v.upper() if is_short_uuid(v) else v.lower()

    @field_validator("image")
    @classmethod
    def _require_absolute_image(cls, v: str | None) -> str | None:
        # Not even ``~``: on a remote host, nothing would expand it.
        if v is not None and not v.startswith("/"):
            raise config_error(ConfigValidationErrorKind.RELATIVE_IMAGE, image=v)
        return v

    @model_validator(mode="after")
    def _require_one_way_to_find_it(self) -> Self:
        match self:
            case UdisksMountConfig(encryption=VeraCryptEncryptionConfig()):
                located = self.image is not None or self.partition_uuid is not None
                if self.device_uuid is not None or not located:
                    raise config_error(ConfigValidationErrorKind.VERACRYPT_LOCATION)
            case UdisksMountConfig(encryption=None, logical_volume=str()):
                # LVM on a drive without encryption needs nothing of nbkp: the
                # filesystem is found by its UUID.
                if self.device_uuid is not None or self.image is None:
                    raise config_error(
                        ConfigValidationErrorKind.LOGICAL_VOLUME_LOCATION,
                    )
            case UdisksMountConfig(
                device_uuid=None,
                partition_uuid=str(),
                encryption=None,
                image=None,
            ):
                pass
            case UdisksMountConfig(device_uuid=None, partition_uuid=None):
                # Without one, the drive is still to be set up or detected.
                if self.drive is None or not self.drive.locates:
                    raise config_error(ConfigValidationErrorKind.DEVICE_UUID_REQUIRED)
            case UdisksMountConfig(device_uuid=None):
                raise config_error(ConfigValidationErrorKind.DEVICE_UUID_REQUIRED)
            case UdisksMountConfig(partition_uuid=str()):
                raise config_error(ConfigValidationErrorKind.PARTITION_UUID_UNUSED)
            case _:
                pass
        return self

    @model_validator(mode="after")
    def _require_exfat_for_a_short_uuid(self) -> Self:
        # A short ID is easily that of something else: FAT has one too, and a full UUID
        # can be cut short by mistake.
        is_exfat = (
            self.encryption is None
            and self.drive is not None
            and self.drive.filesystem == "exfat"
        )
        if (
            self.device_uuid is not None
            and is_short_uuid(self.device_uuid)
            and not is_exfat
        ):
            raise config_error(
                ConfigValidationErrorKind.SHORT_DEVICE_UUID,
                uuid=self.device_uuid,
            )
        return self

    @model_validator(mode="after")
    def _require_encryption_around_volume(self) -> Self:
        if self.volume_uuid is not None and (
            self.encryption is None or self.logical_volume is not None
        ):
            raise config_error(ConfigValidationErrorKind.INNER_VOLUME_LOCATION)
        return self

    @model_validator(mode="after")
    def _require_image_on_volume(self) -> Self:
        if self.on_volume is not None and self.image is None:
            raise config_error(ConfigValidationErrorKind.ON_VOLUME_WITHOUT_IMAGE)
        return self

    @model_validator(mode="after")
    def _require_a_drive_to_describe(self) -> Self:
        if (
            self.drive is not None
            and self.drive.disk is not None
            and self.image is not None
        ):
            raise config_error(ConfigValidationErrorKind.DRIVE_OF_IMAGE)
        if (
            self.drive is not None
            and self.drive.encryption_label is not None
            and not isinstance(self.encryption, LuksEncryptionConfig)
        ):
            raise config_error(ConfigValidationErrorKind.ENCRYPTION_LABEL_UNUSED)
        return self

    @property
    def is_set_up(self) -> bool:
        """Return whether the config says what to find the volume by."""
        return any((self.device_uuid, self.partition_uuid, self.image))

    @property
    def inner_volume(self) -> str | None:
        """What names the volume in the encrypted one or the image, if it holds more."""
        return self.volume_uuid or self.logical_volume

    @property
    def unlock_passphrase_ids(self) -> tuple[CredentialId, ...]:
        """Return the ids of the passphrases that unlock it, none without encryption."""
        return (self.encryption.passphrase_id,) if self.encryption is not None else ()


class NewVolumeConfig(ConfigModel):
    """A volume for ``disks create-script`` to create on this Mac."""

    filesystem_label: str | None = Field(
        default=None,
        min_length=1,
        pattern=r"^[^/:]+$",
        description=(
            "Name of the volume. macOS mounts it at ``/Volumes/<name>``. The default is"
            " the name that the volume has in the config."
        ),
    )


class NewImageConfig(NewVolumeConfig):
    """An image for ``disks create-script`` to create on this Mac."""

    size: str | None = Field(
        default=None,
        pattern=_SIZE_PATTERN,
        description=(
            "Size of the volume, such as ``100GiB``. The APFS volumes in an image share"
            " the space of all of them, and any other has its own."
        ),
    )
    filesystem: Literal["apfs", "hfs+", "exfat"] = Field(
        default="apfs",
        description=(
            "Filesystem of the volume: ``apfs``, ``hfs+`` (Mac OS Extended) or"
            " ``exfat``. One with a ``volume-passphrase-id`` is ``apfs``."
        ),
    )

    @property
    def size_mib(self) -> int | None:
        """Return the size in MiB."""
        return _mib(self.size)


class ApfsMountConfig(BaseMountConfig):
    """An APFS volume of a drive plugged into this Mac, encrypted or not."""

    engine: Literal["apfs"] = Field(
        default="apfs",
        description="Mounts an APFS volume of a drive, on macOS",
    )
    volume_uuid: str | None = Field(
        default=None,
        pattern=_UUID_PATTERN,
        description=(
            "UUID of the APFS volume, from `diskutil info /Volumes/<name>`. It can be"
            " left out until `nbkp disks create-script` has created the volume, which"
            " `drive` then describes."
        ),
    )
    drive: NewVolumeConfig | None = Field(
        default=None,
        description=(
            "The volume to create, while there is no ``volume-uuid``. It can be empty:"
            " ``drive: {}``."
        ),
    )
    passphrase_id: CredentialId | None = Field(
        default=None,
        min_length=1,
        description=(
            "Credential lookup key for the passphrase. Omit for unencrypted volumes."
        ),
    )

    @property
    def unlock_passphrase_ids(self) -> tuple[CredentialId, ...]:
        """Return the ids of the passphrases that unlock it, none without encryption."""
        return (self.passphrase_id,) if self.passphrase_id is not None else ()

    @property
    def is_set_up(self) -> bool:
        """Return whether the config says what to find the volume by."""
        return self.volume_uuid is not None

    @model_validator(mode="after")
    def _require_uuid_or_drive(self) -> Self:
        if self.volume_uuid is None and self.drive is None:
            raise config_error(ConfigValidationErrorKind.APFS_VOLUME_UUID_REQUIRED)
        return self


_IMAGE_VOLUME_UUID = (
    "UUID of the volume, from `diskutil info`. Required when the image holds several."
)


_NEW_IMAGE = "What ``nbkp disks create-script`` creates. Used for nothing else."


_SPARSE_BUNDLE = ".sparsebundle"
_SPARSE_IMAGE = ".sparseimage"


class DiskImageMountConfig(BaseMountConfig):
    """A disk image on this Mac, encrypted or not."""

    engine: Literal["disk-image"] = Field(
        default="disk-image",
        description="Mounts a disk image, on macOS",
    )
    image: _LocalImage = Field(
        ...,
        min_length=1,
        description=(
            "Absolute path to the image: a `.dmg` or a `.sparsebundle`, or a"
            " `.sparseimage` that is not encrypted."
            " `~` is expanded to the user's home directory."
        ),
    )
    on_volume: VolumeSlug | None = Field(default=None, description=_ON_VOLUME)
    passphrase_id: CredentialId | None = Field(
        default=None,
        min_length=1,
        description=(
            "Credential lookup key for the passphrase of the image. Omit for"
            " unencrypted images."
        ),
    )
    volume_uuid: str | None = Field(
        default=None,
        pattern=_UUID_PATTERN,
        description=_IMAGE_VOLUME_UUID,
    )
    volume_passphrase_id: CredentialId | None = Field(
        default=None,
        min_length=1,
        description=(
            "Credential lookup key for the passphrase of the volume in the image, when"
            " that is an encrypted APFS volume. The image can be encrypted or not."
        ),
    )
    compact: bool = Field(
        default=True,
        description=(
            "Give the space that deleted files used in a `.sparsebundle` back to the"
            " drive it is on, each time before nbkp attaches it. Other images are left"
            " alone: a `.dmg` cannot shrink, and `nbkp disks compact` does a"
            " `.sparseimage`."
        ),
    )

    drive: NewImageConfig | None = Field(default=None, description=_NEW_IMAGE)

    @property
    def compacts_before_mount(self) -> bool:
        """Return whether nbkp compacts the image before it attaches it."""
        return self.compact and self.image.rstrip("/").endswith(_SPARSE_BUNDLE)

    @property
    def is_compactable(self) -> bool:
        """Return whether macOS can compact an image of its format."""
        return self.image.rstrip("/").endswith((_SPARSE_BUNDLE, _SPARSE_IMAGE))

    @property
    def unlock_passphrase_ids(self) -> tuple[CredentialId, ...]:
        """Return the ids of the passphrases that unlock it, none without encryption."""
        ids = (self.passphrase_id, self.volume_passphrase_id)
        return tuple(i for i in ids if i is not None)

    @model_validator(mode="after")
    def _require_supported_image(self) -> Self:
        # diskutil refuses to attach an encrypted one: "Operation not supported".
        if self.passphrase_id is not None and self.image.endswith(_SPARSE_IMAGE):
            raise config_error(
                ConfigValidationErrorKind.UNSUPPORTED_DISK_IMAGE,
                image=self.image,
            )
        return self


class VeraCryptMountConfig(BaseMountConfig):
    """A VeraCrypt volume in a file on this Mac, opened with VeraCrypt."""

    engine: Literal["veracrypt"] = Field(
        default="veracrypt",
        description="Mounts a VeraCrypt volume in a file, on macOS",
    )
    image: _LocalImage = Field(
        ...,
        min_length=1,
        description=(
            "Absolute path to the file that is the volume."
            " `~` is expanded to the user's home directory."
        ),
    )
    on_volume: VolumeSlug | None = Field(default=None, description=_ON_VOLUME)
    passphrase_id: CredentialId = Field(
        ...,
        min_length=1,
        description="Credential lookup key for the password",
    )
    pim: int | None = Field(default=None, ge=1, le=_MAX_PIM, description=_PIM)
    volume_uuid: str | None = Field(
        default=None,
        pattern=_UUID_PATTERN,
        description=_IMAGE_VOLUME_UUID,
    )

    drive: NewImageConfig | None = Field(default=None, description=_NEW_IMAGE)

    @property
    def unlock_passphrase_ids(self) -> tuple[CredentialId, ...]:
        """Return the ids of the passwords that unlock it: always one."""
        return (self.passphrase_id,)


class GocryptfsMountConfig(BaseMountConfig):
    """A folder of a Linux host that gocryptfs encrypts, file by file."""

    engine: Literal["gocryptfs"] = Field(
        default="gocryptfs",
        description="Decrypts a folder with gocryptfs, on Linux",
    )
    encrypted_dir: str = Field(
        ...,
        min_length=1,
        description=(
            "Absolute path of the folder with the encrypted files, on the host of the"
            " volume. The ``path`` of the volume is where they show decrypted."
        ),
    )
    on_volume: VolumeSlug | None = Field(
        default=None,
        description=(
            "Slug of the volume that the encrypted folder is on. It is only needed"
            " when that volume has no ``path``, as for a disk image."
        ),
    )
    passphrase_id: CredentialId = Field(
        ...,
        min_length=1,
        description="Credential lookup key for the passphrase",
    )

    @field_validator("encrypted_dir")
    @classmethod
    def _require_absolute_dir(cls, v: str) -> str:
        # Not even ``~``: on a remote host, nothing would expand it.
        if not v.startswith("/"):
            raise config_error(ConfigValidationErrorKind.RELATIVE_FOLDER, folder=v)
        return v.rstrip("/") or "/"

    @property
    def unlock_passphrase_ids(self) -> tuple[CredentialId, ...]:
        """Return the ids of the passphrases that unlock it: always one."""
        return (self.passphrase_id,)


class FscryptMountConfig(BaseMountConfig):
    """A folder of a Linux host that its filesystem encrypts, with fscrypt."""

    engine: Literal["fscrypt"] = Field(
        default="fscrypt",
        description=(
            "Unlocks the folder at the ``path`` of the volume with fscrypt, on Linux"
        ),
    )
    on_volume: VolumeSlug | None = Field(
        default=None,
        description=(
            "Slug of the volume that the folder is on. It is only needed when that"
            " volume has no ``path``, as for a disk image."
        ),
    )
    passphrase_id: CredentialId = Field(
        ...,
        min_length=1,
        description="Credential lookup key for the passphrase",
    )

    @property
    def unlock_passphrase_ids(self) -> tuple[CredentialId, ...]:
        """Return the ids of the passphrases that unlock it: always one."""
        return (self.passphrase_id,)


type MountEngineName = Literal[
    "udisks",
    "apfs",
    "disk-image",
    "veracrypt",
    "gocryptfs",
    "fscrypt",
]
"""The way nbkp mounts a volume: the ``engine`` of its mount config."""

MountConfig = (
    UdisksMountConfig
    | ApfsMountConfig
    | DiskImageMountConfig
    | VeraCryptMountConfig
    | GocryptfsMountConfig
    | FscryptMountConfig
)
"""How nbkp mounts a volume: one model per mount engine."""


def image_of(mount: MountConfig) -> str | None:
    """Return the path of the disk image *mount* mounts, ``None`` for a drive."""
    match mount:
        case DiskImageMountConfig() | UdisksMountConfig() | VeraCryptMountConfig():
            return mount.image
        case ApfsMountConfig() | GocryptfsMountConfig() | FscryptMountConfig():
            return None


class LocalVolume(ConfigModel):
    """
    A volume on the machine nbkp runs on.

    ``path`` is required unless ``mount`` is set, and must be absolute after
    ``~`` is expanded.
    """

    type: Literal["local"] = "local"
    slug: Annotated[VolumeSlug, SLUG_RULE]
    path: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Absolute path to the volume."
            " `~` is expanded to the user's home directory."
            " Trailing slashes are stripped."
            " Optional only for mount-managed volumes: when omitted, the"
            " mountpoint that udisks (``/run/media/<user>/<label>``) or macOS"
            " (``/Volumes/<name>``) chooses is discovered at runtime."
            " Required when ``mount`` is not set."
        ),
    )
    mount: MountConfig | None = Field(
        default=None,
        discriminator="engine",
        description=(
            "Mount management config."
            " When set, nbkp manages the volume's mount lifecycle."
        ),
    )
    in_place_snapshots: VolumeInPlaceSnapshotsConfig | None = Field(
        default=None,
        description=(
            "Snapshots to take of each folder of this volume that a sync endpoint names"
            " and that has no `snapshots`, kept on the volume itself"
        ),
    )

    @field_validator("path", mode="before")
    @classmethod
    def normalize_path(cls, v: object) -> object:
        """Return the path with ``~`` expanded and trailing slashes stripped."""
        if not isinstance(v, str):
            return v
        return str(Path(v).expanduser())

    @field_validator("path", mode="after")
    @classmethod
    def _require_absolute_path(cls, v: str | None) -> str | None:
        # A relative path would resolve against whichever directory nbkp is
        # started from, so the volume would move between a shell and a timer.
        if v is not None and not Path(v).is_absolute():
            raise config_error(
                ConfigValidationErrorKind.RELATIVE_PATH,
                path=v,
            )
        return v

    @model_validator(mode="after")
    def _require_path_without_mount(self) -> LocalVolume:
        _validate_path_requirement(self)
        return self


class RemoteVolume(ConfigModel):
    """
    A volume on a host nbkp reaches through one of its SSH endpoints.

    ``path`` is required unless ``mount`` is set; it is a path on the remote
    host, so ``~`` is left for SSH and rsync to resolve.
    """

    type: Literal["remote"] = "remote"
    slug: Annotated[VolumeSlug, SLUG_RULE]
    ssh_endpoint: SshEndpointSlug = Field(
        ...,
        min_length=1,
        description="Primary SSH endpoint slug",
    )
    ssh_endpoints: list[SshEndpointSlug] | None = Field(
        default=None,
        description="Candidate endpoints for auto-selection",
    )
    path: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "Absolute path on the remote host."
            " Trailing slashes are stripped."
            " `~` is not expanded"
            " (it refers to the remote user's home"
            " and is resolved by SSH/rsync)."
            " Optional only for mount-managed volumes: when omitted, the"
            " mountpoint udisks chooses (``/run/media/<user>/<label>``) is"
            " discovered at runtime. Required when ``mount`` is not set."
        ),
    )
    mount: UdisksMountConfig | GocryptfsMountConfig | FscryptMountConfig | None = Field(
        default=None,
        discriminator="engine",
        description=(
            "Mount management config."
            " When set, nbkp manages the volume's mount lifecycle."
        ),
    )
    in_place_snapshots: VolumeInPlaceSnapshotsConfig | None = Field(
        default=None,
        description=(
            "Snapshots to take of each folder of this volume that a sync endpoint names"
            " and that has no `snapshots`, kept on the volume itself"
        ),
    )

    @field_validator("mount", mode="before")
    @classmethod
    def _choose_engine(cls, v: object) -> object:
        """Refuse an engine of a Mac, and take udisks when none is given."""
        match v:
            case {"engine": "apfs" | "disk-image" | "veracrypt" as engine}:
                raise config_error(
                    ConfigValidationErrorKind.MACOS_ENGINE_ON_REMOTE,
                    engine=engine,
                )
            case dict() if "engine" not in v:
                return {**v, "engine": "udisks"}
            case _:
                return v

    @field_validator("path", mode="before")
    @classmethod
    def normalize_path(cls, v: object) -> object:
        """Return the path with trailing slashes stripped, keeping ``/`` itself."""
        # An empty string stays empty for min_length to reject: collapsing it
        # to "/" would point an unfilled template value at the remote root.
        match v:
            case str() if v:
                return v.rstrip("/") or "/"
            case _:
                return v

    @field_validator("path", mode="after")
    @classmethod
    def _require_absolute_path(cls, v: str | None) -> str | None:
        # ``~`` is the remote user's home, resolved by SSH and rsync; any other
        # relative path silently depends on where the remote shell starts.
        if v is not None and not v.startswith(("/", "~")):
            raise config_error(
                ConfigValidationErrorKind.RELATIVE_PATH,
                path=v,
            )
        return v

    @property
    def endpoint_candidates(self) -> list[SshEndpointSlug]:
        """
        Return the endpoints resolution picks from, in order.

        ``ssh-endpoints`` when set (``ssh-endpoint`` is then not a candidate), else the
        primary alone.
        """
        return list(self.ssh_endpoints or [self.ssh_endpoint])

    @model_validator(mode="after")
    def _require_path_without_mount(self) -> RemoteVolume:
        _validate_path_requirement(self)
        return self


def _validate_path_requirement(volume: LocalVolume | RemoteVolume) -> None:
    """
    Require ``path`` on a volume that is not mount-managed.

    Mount-managed volumes may omit ``path`` (the mountpoint is discovered at runtime).
    Externally-mounted volumes must declare ``path``: it is their only locator.
    """
    if volume.path is not None:
        return
    match volume.mount:
        case None:
            kind = ConfigValidationErrorKind.PATH_REQUIRED
        case GocryptfsMountConfig() | FscryptMountConfig():
            # Nothing chooses a mountpoint for it.
            kind = ConfigValidationErrorKind.PATH_REQUIRED_BY_ENGINE
        case _:
            return
    raise config_error(kind, volume=volume.slug)


Volume = Annotated[LocalVolume | RemoteVolume, Field(discriminator="type")]


@dataclass(frozen=True)
class ImageLocation:
    """
    Where the disk image or the encrypted folder that holds a volume is.

    The volumes of a disk image share it, and so its attachment.
    """

    ssh_endpoint: SshEndpointSlug | None
    """The host it is on, ``None`` for this one."""
    path: str


@dataclass(frozen=True)
class ContainerLocation:
    """
    Where an encrypted volume that holds several others is.

    Those share it, and so its unlocking.
    """

    ssh_endpoint: SshEndpointSlug | None
    """The host it is on, ``None`` for this one."""
    device: str
    """What the config finds it by: a UUID, or the path of its disk image."""


def volume_uuid_of(mount: MountConfig) -> str | None:
    """Return the UUID that tells the volume from the others in its disk image."""
    match mount:
        case UdisksMountConfig():
            return mount.device_uuid or mount.partition_uuid
        case ApfsMountConfig() | DiskImageMountConfig() | VeraCryptMountConfig():
            return mount.volume_uuid
        case GocryptfsMountConfig() | FscryptMountConfig():
            return None


def folder_of(volume: Volume) -> str | None:
    """Return the encrypted folder that *volume* shows, ``None`` for any other."""
    match volume.mount:
        case GocryptfsMountConfig(encrypted_dir=folder):
            return folder
        case FscryptMountConfig():
            return volume.path
        case _:
            return None


def image_location(volume: Volume) -> ImageLocation | None:
    """Return what *volume* is in, ``None`` for a drive and one nbkp does not mount."""
    image = image_of(volume.mount) if volume.mount is not None else None
    path = image if image is not None else folder_of(volume)
    return ImageLocation(endpoint_of(volume), path) if path is not None else None


def on_volume_of(volume: Volume) -> VolumeSlug | None:
    """Return the volume that the config says *volume* is stored on."""
    match volume.mount:
        case (
            DiskImageMountConfig()
            | UdisksMountConfig()
            | VeraCryptMountConfig()
            | GocryptfsMountConfig()
            | FscryptMountConfig()
        ):
            return volume.mount.on_volume
        case ApfsMountConfig() | None:
            return None


def container_location(volume: Volume) -> ContainerLocation | None:
    """Return the encrypted volume that holds *volume* and others, if any."""
    match volume.mount:
        case UdisksMountConfig(inner_volume=str(), encryption=e) as mount if e:
            uuid = mount.device_uuid or mount.partition_uuid
            device = uuid.lower() if uuid is not None else mount.image
            return ContainerLocation(endpoint_of(volume), device or "")
        case _:
            return None


def endpoint_of(volume: Volume) -> SshEndpointSlug | None:
    """Return the host of *volume*, ``None`` for this one."""
    return volume.ssh_endpoint if isinstance(volume, RemoteVolume) else None


def _are_both_new(mount: MountConfig, other: MountConfig) -> bool:
    """Return whether both are still to be created, and then get their UUIDs."""
    return all(
        isinstance(m, DiskImageMountConfig | VeraCryptMountConfig)
        and m.volume_uuid is None
        and m.drive is not None
        for m in (mount, other)
    )


def in_same_place(mount: MountConfig, other: MountConfig) -> bool:
    """Return whether two volumes of one disk image could be the same one."""
    if _are_both_new(mount, other):
        return False
    uuids = [volume_uuid_of(m) for m in (mount, other)]
    volumes = [
        m.inner_volume if isinstance(m, UdisksMountConfig) else None
        for m in (mount, other)
    ]
    return (
        None in uuids or len({u.lower() for u in uuids if u is not None}) == 1
    ) and (None in volumes or volumes[0] == volumes[1])


def join_subdir(base: str, subdir: str | None) -> str:
    """Return *base* with *subdir* appended after a ``/``, or *base* if no subdir."""
    return f"{base}/{subdir}" if subdir is not None else base


def resolve_endpoint_path(
    volume: LocalVolume | RemoteVolume,
    subdir: str | None,
) -> str:
    """
    Return the volume's path joined with the endpoint's subdirectory.

    The volume's ``path`` must be resolved by this point, either declared in config or
    filled in from the discovered mountpoint after mounting (see
    ``mountengine.observation.apply_effective_paths``); ``ValueError`` otherwise.
    """
    if volume.path is None:
        msg = f"volume '{volume.slug}': mount path not resolved"
        raise ValueError(msg)
    return join_subdir(volume.path, subdir)


def is_same_drive(volume: Volume, other: Volume) -> bool:
    """Return whether the config has one drive under two names, as on two hosts."""
    if volume.mount is None or other.mount is None:
        return False
    # Without a UUID, two mounts only look alike.
    return (
        volume_uuid_of(volume.mount) is not None
        and volume_uuid_of(other.mount) is not None
        and in_same_place(volume.mount, other.mount)
    )
