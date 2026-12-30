"""Describing a drive that is plugged in, as a new volume of the config."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path

import yaml

from nbkp.config import (
    DISKS_FILE,
    FRAGMENT_DIRS,
    LOCAL_HOST_SLUG,
    ApfsMountConfig,
    Config,
    CredentialId,
    DriveConfig,
    LuksEncryptionConfig,
    SshEndpointSlug,
    UdisksMountConfig,
    VolumeSlug,
)
from nbkp.disks.attached import volumes_with
from nbkp.disks.configfile import create_file
from nbkp.mountengine.apfs import drive as apfs_drive
from nbkp.mountengine.attached import AttachedDisk
from nbkp.mountengine.comparison import BlockDevice
from nbkp.mountengine.engines import DriveEngineName
from nbkp.mountengine.udisks.drive import LUKS, describe, identify, volumes_on
from nbkp.mountengine.udisks.drive_layout import FORMATS

BY_ID = "/dev/disk/by-id/"


class AdditionKind(StrEnum):
    """Whether a drive can be described and, if not, why."""

    EXISTING = auto()
    """It holds a volume, which is described as it is."""
    NEW = auto()
    """It is still to be created."""
    NOT_ATTACHED = auto()
    HOLDS_SYSTEM = auto()
    ALREADY_DESCRIBED = auto()
    NO_LASTING_NAME = auto()
    """Only a name like ``/dev/sda``, which another disk can have the next time."""
    SEVERAL = auto()
    """It holds several volumes."""
    NOT_RECOGNIZED = auto()
    """It holds something that is not known, such as a VeraCrypt volume."""
    NO_UUID = auto()
    NO_APFS_VOLUME = auto()
    """It holds none, and nbkp mounts no other volume of a drive on a Mac."""
    CREATED_ON_LINUX_ONLY = auto()
    """It is blank or to be erased, and nbkp has no script for that on a Mac."""


@dataclass(frozen=True)
class NewDrive:
    """What a drive that is still to be created is to be."""

    filesystem: str = "btrfs"
    encrypted: bool = True


@dataclass(frozen=True)
class Addition:
    """What ``disks add`` makes of a disk."""

    kind: AdditionKind
    engine: DriveEngineName
    """The one for the drives of the host."""
    mount: UdisksMountConfig | ApfsMountConfig | None = None
    """The one of the new volume, for ``EXISTING`` and ``NEW``."""
    is_locked: bool = False
    """Whether its filesystem could not be read."""
    contents: tuple[BlockDevice, ...] = ()
    volumes: tuple[VolumeSlug, ...] = ()
    """Those that describe it already."""


def describe_disk(
    name: VolumeSlug,
    disk_name: str,
    disks: Sequence[AttachedDisk],
    config: Config,
    *,
    engine: DriveEngineName,
    new: NewDrive,
    erase: bool = False,
    new_uuid: Callable[[], str],
) -> Addition:
    """
    Return the volume *name* on the disk *disk_name*, one of *disks*.

    It is described as it is or, when *erase* says so or it is blank, as *new* is to be.
    *engine* is the one for the drives of the host.
    """
    link = disk_name if disk_name.startswith("/") else f"{BY_ID}{disk_name}"
    disk = next((d for d in disks if link in {*d.links, d.device.path}), None)
    if disk is None:
        return Addition(AdditionKind.NOT_ATTACHED, engine)
    if disk.holds_system:
        return Addition(AdditionKind.HOLDS_SYSTEM, engine, contents=disk.contents)
    described = _described_by(disk, config)
    if described:
        return Addition(AdditionKind.ALREADY_DESCRIBED, engine, volumes=described)
    match engine:
        case "udisks":
            return _describe_udisks(
                name,
                disk,
                link,
                new=new,
                erase=erase,
                new_uuid=new_uuid,
            )
        case "apfs":
            return _describe_apfs(name, disk, erase=erase)


def _describe_apfs(name: VolumeSlug, disk: AttachedDisk, *, erase: bool) -> Addition:
    contents = disk.contents
    if erase or not contents:
        return Addition(AdditionKind.CREATED_ON_LINUX_ONLY, "apfs", contents=contents)
    match apfs_drive.volumes_on(disk):
        case [BlockDevice(uuid=str() as uuid) as device]:
            passphrase_id = CredentialId(name) if device.encrypted else None
            mount = ApfsMountConfig(volume_uuid=uuid, passphrase_id=passphrase_id)
            return Addition(AdditionKind.EXISTING, "apfs", mount, contents=(device,))
        case [device]:
            return Addition(AdditionKind.NO_UUID, "apfs", contents=(device,))
        case []:
            return Addition(AdditionKind.NO_APFS_VOLUME, "apfs", contents=contents)
        case several:
            return Addition(AdditionKind.SEVERAL, "apfs", contents=several)


def _describe_udisks(
    name: VolumeSlug,
    disk: AttachedDisk,
    link: str,
    *,
    new: NewDrive,
    erase: bool,
    new_uuid: Callable[[], str],
) -> Addition:
    contents = disk.contents
    if erase or not contents:
        if not disk.links:
            return Addition(AdditionKind.NO_LASTING_NAME, "udisks")
        # The name that was given, as somebody chose it.
        kept = link if link in disk.links else disk.links[0]
        mount = _new_mount(name, kept, new, new_uuid())
        return Addition(AdditionKind.NEW, "udisks", mount, contents=contents)
    match volumes_on(disk):
        case [device]:
            return _describe_existing(name, disk, device, link)
        case []:
            return Addition(AdditionKind.NOT_RECOGNIZED, "udisks", contents=contents)
        case _:
            return Addition(AdditionKind.SEVERAL, "udisks", contents=contents)


def _described_by(disk: AttachedDisk, config: Config) -> tuple[VolumeSlug, ...]:
    by_uuid = [s for d in disk.devices for s in volumes_with(d[-1], config)]
    by_name = [
        slug
        for slug, volume in config.volumes.items()
        if isinstance(volume.mount, UdisksMountConfig)
        and volume.mount.drive is not None
        and volume.mount.drive.disk in disk.links
    ]
    return tuple(dict.fromkeys([*by_uuid, *by_name]))


def _describe_existing(
    name: VolumeSlug,
    disk: AttachedDisk,
    device: BlockDevice,
    link: str,
) -> Addition:
    is_luks = device.filesystem == LUKS
    key, uuid = identify(device, encrypted=is_luks)
    if uuid is None:
        return Addition(AdditionKind.NO_UUID, "udisks", contents=(device,))
    encryption = (
        LuksEncryptionConfig(passphrase_id=CredentialId(name)) if is_luks else None
    )
    found_by = UdisksMountConfig.model_validate({key: uuid, "encryption": encryption})
    lineage = next(d for d in disk.devices if d[-1] == device)
    links = [link] if link in disk.links else disk.links
    found = describe(found_by, lineage, disk.devices, links)
    return Addition(
        AdditionKind.EXISTING,
        "udisks",
        found_by.model_copy(update={"drive": found.drive}),
        is_locked=found.is_locked,
        contents=(device,),
    )


def _new_mount(
    name: VolumeSlug,
    disk: str,
    new: NewDrive,
    uuid: str,
) -> UdisksMountConfig:
    format_ = FORMATS[new.filesystem]
    has_uuid = new.encrypted or format_.uuid is not None
    # Each layer has a name of its own, as links to all of them share a directory.
    labels = [f"{name}-{new.filesystem}", name]
    encryption = LuksEncryptionConfig(passphrase_id=CredentialId(name))
    return UdisksMountConfig(
        device_uuid=uuid if has_uuid else None,
        partition_uuid=None if has_uuid else uuid,
        encryption=encryption if new.encrypted else None,
        drive=DriveConfig(
            disk=disk,
            partition_label=_first_fitting([f"{name}-part", name], 36),
            encryption_label=(
                _first_fitting([f"{name}-luks"], 47) if new.encrypted else None
            ),
            filesystem=new.filesystem,
            filesystem_label=_first_fitting(labels, format_.max_label),
        ),
    )


def _first_fitting(labels: Sequence[str], limit: int) -> str | None:
    return next((label for label in labels if len(label) <= limit), None)


def volume_entry(
    host: SshEndpointSlug,
    mount: UdisksMountConfig | ApfsMountConfig,
) -> dict[str, object]:
    """Return what the config has for a volume on *host*."""
    where = (
        {"type": "local"}
        if host == LOCAL_HOST_SLUG
        else {"type": "remote", "ssh-endpoint": host}
    )
    described = mount.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    # It is the default, and yet what tells the reader which section this is.
    ordered = {"engine": mount.engine, **described}
    return {
        **where,
        "mount": _typed(ordered, mount)
        if isinstance(mount, UdisksMountConfig)
        else ordered,
    }


def _typed(entry: dict[str, object], mount: UdisksMountConfig) -> dict[str, object]:
    match entry, mount.encryption:
        case {"encryption": dict() as encryption}, LuksEncryptionConfig(type=type_):
            return {**entry, "encryption": {"type": type_, **encryption}}
        case _:
            return entry


def volume_path(directory: Path, name: VolumeSlug) -> Path:
    """Return the file to add the volume *name* in, to the config in *directory*."""
    # Resolved, as the config is often a link into a repository of dotfiles.
    return (directory / FRAGMENT_DIRS[DISKS_FILE]).resolve() / f"{name}.yaml"


def write_volume(path: Path, name: VolumeSlug, entry: Mapping[str, object]) -> None:
    """
    Create the file at *path*, that adds the volume to the config.

    Raises :class:`~nbkp.disks.configfile.DisksFileError`, also when there is one.
    """
    text = yaml.safe_dump(
        {"volumes": {name: dict(entry)}},
        sort_keys=False,
        allow_unicode=True,
        width=1000,
    )
    create_file(path, text)
