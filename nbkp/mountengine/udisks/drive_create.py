"""
The script that partitions, encrypts and formats disks as the config describes them.

It creates disk images and encrypted folders too, each under another name until it is
done.

It takes root and destroys what the disks hold, so nbkp never runs it: somebody reads
it, runs it, and types the name of each drive.

The script can be run again, also after it was stopped halfway. Until a drive is done,
its partitions have a name that says so (:data:`UNFINISHED`), as their UUIDs are there
long before their filesystems are.
"""

import shlex
from collections.abc import Sequence
from dataclasses import dataclass

from nbkp.config import VeraCryptEncryptionConfig, is_short_uuid
from nbkp.mountengine.folder_create import (
    FSCRYPT,
    FSCRYPT_CONF,
    FSCRYPT_FILESYSTEM,
    FSCRYPT_KERNEL_FEATURE,
    GOCRYPTFS,
    GOCRYPTFS_CONFIG_FILE,
    NEW_FOLDER_SUFFIX,
    NewFolder,
)
from nbkp.mountengine.udisks.device import LogicalVolumeDevice
from nbkp.mountengine.udisks.drive import UNFINISHED
from nbkp.mountengine.udisks.drive_layout import (
    FORMATS,
    DiskLayout,
    Format,
    NewVolume,
    PartitionLayout,
    is_quick_to_guess,
)
from nbkp.shelltemplate import render


@dataclass(frozen=True)
class NewDrive:
    """A drive, or a disk image, to create."""

    layout: DiskLayout
    destroy_data: bool = False
    """Whether its disk can hold something."""

    @property
    def owner(self) -> str:
        """Return the user who attaches it, and who a disk image has to belong to."""
        return self.layout.volumes[0].owner

    @property
    def name(self) -> str:
        """Return the names of its volumes, which are typed to confirm."""
        return " ".join(volume.name for volume in self.layout.volumes)


NEW_IMAGE_SUFFIX = ".nbkp-new"
"""What the name of a disk image ends with until all of it is there."""

_DEFAULT_PARTITION_LABEL = "nbkp"
"""The name of a partition when the config gives none."""

_LUKS, _LINUX, _SHARED = "8309", "8300", "0700"
"""What a partition holds, as sgdisk writes it."""

# VeraCrypt takes a shorter password only with this PIM or more.
_LEAST_PIM, _LEAST_PASSWORD = 485, 20

_TOOLS = ("blkid", "blockdev", "flock", "lsblk", "partx", "sgdisk", "wipefs")


def generate_create_script(
    drives: Sequence[NewDrive],
    folders: Sequence[NewFolder] = (),
) -> str:
    """
    Return the script that creates *drives* and *folders*, all of one host.

    It can be run again: it leaves alone the drives that are there, and starts over one
    that it did not finish.
    """
    partitions = [p for drive in drives for p in drive.layout.partitions]
    return render(
        "nbkp.mountengine.udisks",
        "create-drives.sh.j2",
        unfinished=UNFINISHED,
        drives=drives,
        folders=folders,
        folder_config=GOCRYPTFS_CONFIG_FILE,
        new_folder_suffix=NEW_FOLDER_SUFFIX,
        folder_tools=_folder_tools(folders),
        fscrypt=FSCRYPT,
        fscrypt_conf=FSCRYPT_CONF,
        fscrypt_kernel_feature=FSCRYPT_KERNEL_FEATURE,
        fscrypt_filesystem=FSCRYPT_FILESYSTEM,
        new_image_suffix=NEW_IMAGE_SUFFIX,
        tools=_tools(drives) if drives else [],
        uses_veracrypt=any(
            isinstance(p.encryption, VeraCryptEncryptionConfig) for p in partitions
        ),
        owners=sorted(
            {v.owner for p in partitions for v in p.volumes}
            | {folder.owner for folder in folders},
        ),
        least_pim=_LEAST_PIM,
        least_password=_LEAST_PASSWORD,
        needs_long_password=_needs_long_password,
        is_quick_to_guess=is_quick_to_guess,
        new_partitions=_new_partitions,
        partition_names=_partition_names,
        luks_options=_luks_options,
        inner_partitions=_inner_partitions,
        filesystems=_filesystems,
    )


def _folder_tools(folders: Sequence[NewFolder]) -> list[str]:
    used = {folder.tool for folder in folders}
    return sorted(
        {
            *(["runuser"] if folders else []),
            *([GOCRYPTFS] if GOCRYPTFS in used else []),
            *([FSCRYPT, "findmnt", "tune2fs"] if FSCRYPT in used else []),
        },
    )


def _tools(drives: Sequence[NewDrive]) -> list[str]:
    partitions = [p for drive in drives for p in drive.layout.partitions]
    return sorted(
        {
            *_TOOLS,
            *(
                _format_of(volume).command.split()[0]
                for partition in partitions
                for volume in partition.volumes
            ),
            *(
                command.split()[0]
                for partition in partitions
                for volume in partition.volumes
                if (command := _set_short_uuid(volume)) is not None
            ),
            *(["losetup"] if any(d.layout.image is not None for d in drives) else []),
            *(["cryptsetup"] if any(p.encryption for p in partitions) else []),
            *(
                ["lvcreate", "vgchange", "vgcreate", "vgs"]
                if any(p.volume_group for p in partitions)
                else []
            ),
        },
    )


def _format_of(volume: NewVolume) -> Format:
    return FORMATS[volume.drive.filesystem or ""]


def _needs_long_password(partition: PartitionLayout) -> bool:
    match partition.encryption:
        case VeraCryptEncryptionConfig(pim=int() as pim):
            return pim < _LEAST_PIM
        case _:
            return False


def _new_partitions(drive: NewDrive) -> list[str]:
    """Return the options of sgdisk that create each partition of the disk."""
    return [
        _new_partition(number, partition)
        for number, partition in enumerate(drive.layout.partitions, start=1)
    ]


def _new_partition(number: int, partition: PartitionLayout) -> str:
    kind = _LUKS if partition.encryption is not None else _type(partition.volumes[0])
    guid = partition.volumes[0].mount.partition_uuid
    return " ".join(
        [
            _space(number, partition.size_mib),
            f'--change-name="{number}:$unfinished"',
            f"--typecode={number}:{kind}",
            *([f"--partition-guid={number}:{guid}"] if guid is not None else []),
        ],
    )


def _partition_names(drive: NewDrive) -> list[str]:
    """Return the options of sgdisk that give each partition its own name."""
    return [
        "--change-name="
        + shlex.quote(f"{n}:{p.drive.partition_label or _DEFAULT_PARTITION_LABEL}")
        for n, p in enumerate(drive.layout.partitions, start=1)
    ]


def _inner_partitions(partition: PartitionLayout) -> list[str]:
    """Return the options of sgdisk for the partitions of an encrypted volume."""
    return [
        f"{_space(n, v.drive.size_mib)} --typecode={n}:{_type(v)}"
        for n, v in enumerate(partition.volumes, start=1)
    ]


def _space(number: int, size_mib: int | None) -> str:
    end = f"+{size_mib}M" if size_mib is not None else "0"
    return f"--new={number}:0:{end}"


def _type(volume: NewVolume) -> str:
    return _LINUX if _format_of(volume).has_owners else _SHARED


def _luks_options(partition: PartitionLayout) -> str:
    [first, *_] = partition.volumes
    label = partition.drive.encryption_label
    return " ".join(
        [
            f"--uuid={first.mount.device_uuid or ''}",
            *([f"--label={shlex.quote(label)}"] if label is not None else []),
            *(
                ["--pbkdf=pbkdf2", "--pbkdf-force-iterations=1000"]
                if is_quick_to_guess(first.mount)
                else []
            ),
        ],
    )


def _filesystems(partition: PartitionLayout) -> list[dict[str, str | None]]:
    """Return what the template needs to make each filesystem in *partition*."""
    return [
        _filesystem(partition, number, volume)
        for number, volume in enumerate(partition.volumes, start=1)
    ]


def _filesystem(
    partition: PartitionLayout,
    number: int,
    volume: NewVolume,
) -> dict[str, str | None]:
    logical, size = LogicalVolumeDevice.of(volume.mount), volume.drive.size_mib
    if logical is not None:
        device, uuid = shlex.quote(logical.path), None
    elif partition.is_shared:
        device, uuid = f'"${{loop}}p{number}"', volume.mount.volume_uuid
    elif partition.encryption is not None:
        device, uuid = '"/dev/mapper/$mapper"', None
    else:
        device, uuid = '"$partition"', volume.mount.device_uuid
    return {
        "device": device,
        "make": _make_filesystem(volume, uuid),
        "set_short_uuid": _set_short_uuid(volume),
        # nbkp is not root, so it is given what has owners.
        "owner": volume.owner if _format_of(volume).has_owners else None,
        "logical_volume": logical.name if logical is not None else None,
        "extent": f"--size {size}m" if size is not None else "--extents 100%FREE",
    }


def _set_short_uuid(volume: NewVolume) -> str | None:
    """Return the command that gives the filesystem the short ID of the config."""
    command, uuid = _format_of(volume).short_uuid, volume.mount.device_uuid
    return (
        f"{command} 0x{uuid.replace('-', '')}"
        if command is not None and uuid is not None and is_short_uuid(uuid)
        else None
    )


def _make_filesystem(volume: NewVolume, uuid: str | None) -> str:
    format_, label = _format_of(volume), volume.drive.filesystem_label
    return " ".join(
        [
            format_.command,
            *(
                [f"{format_.uuid}{uuid}"]
                if format_.uuid is not None and uuid is not None
                else []
            ),
            *([f"{format_.label} {shlex.quote(label)}"] if label is not None else []),
        ],
    )
