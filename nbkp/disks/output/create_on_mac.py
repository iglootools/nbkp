"""Word what ``disks create-script`` would create on a Mac."""

from nbkp.config import (
    ApfsMountConfig,
    DiskImageMountConfig,
    VeraCryptMountConfig,
    Volume,
)
from nbkp.disks.create import Creation, CreationKind

type MacMountConfig = ApfsMountConfig | DiskImageMountConfig | VeraCryptMountConfig


def mac_summary(creation: Creation, mount: MacMountConfig) -> str | None:
    """Return what is particular to a volume on a Mac, ``None`` for the rest."""
    match mount, creation.kind:
        case ApfsMountConfig(), CreationKind.READY:
            return (
                "would ask for its drive, and add it to the APFS container there. It"
                " ERASES a blank drive to make one. Then:"
            )
        case ApfsMountConfig(), CreationKind.HOLDS_DATA:
            return "would ask for its drive and ERASE it, whatever it holds, then:"
        case _:
            return None


def mac_steps(volume: Volume, mount: MacMountConfig, *, has_others: bool) -> list[str]:
    """Return what the script does to create the volume."""
    label = mount.drive.filesystem_label if mount.drive is not None else None
    name = label if label is not None else volume.slug
    match mount:
        case ApfsMountConfig():
            encrypted = " encrypted" if mount.passphrase_id is not None else ""
            return [f"add the{encrypted} APFS volume {name}", _PRINT_UUID]
        case VeraCryptMountConfig():
            return [
                "encrypt it with VeraCrypt",
                *(_add(mount, name) if has_others else [_format(mount, name)]),
            ]
        case DiskImageMountConfig():
            inner = mount.volume_passphrase_id is not None
            return [
                *(["encrypt it"] if mount.passphrase_id is not None else []),
                *(
                    _add(mount, name, encrypted=inner)
                    if inner or has_others
                    else [_format(mount, name)]
                ),
            ]


_PRINT_UUID = "print its UUID, for you to add to the config as `volume-uuid`"

_FILESYSTEMS = {"apfs": "APFS", "hfs+": "Mac OS Extended", "exfat": "exFAT"}


type _ImageMount = DiskImageMountConfig | VeraCryptMountConfig


def _add(mount: _ImageMount, name: str, *, encrypted: bool = False) -> list[str]:
    """Return how the volume is put beside others, or in an image that is open."""
    filesystem = _filesystem(mount)
    kind = f"{'encrypted ' if encrypted else ''}{_FILESYSTEMS[filesystem]}"
    what = "volume" if filesystem == "apfs" else "partition"
    return [f"add the {kind} {what} {name}", _PRINT_UUID]


def _format(mount: _ImageMount, name: str) -> str:
    return f"format it as {_FILESYSTEMS[_filesystem(mount)]}, named {name}"


def _filesystem(mount: _ImageMount) -> str:
    return mount.drive.filesystem if mount.drive is not None else "apfs"
