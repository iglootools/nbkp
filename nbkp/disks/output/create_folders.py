"""What ``disks create-script`` says about an encrypted folder."""

from pathlib import PurePosixPath

from nbkp.config import FscryptMountConfig, GocryptfsMountConfig, Volume
from nbkp.disks.creation import Creation, CreationKind

type FolderMount = GocryptfsMountConfig | FscryptMountConfig
"""The engines that open an encrypted folder."""


def folder_summary(
    creation: Creation,
    volume: Volume,
    mount: FolderMount,
) -> str | None:
    """Return what is particular to an encrypted folder, ``None`` for the rest."""
    path = volume.path or ""
    folder = mount.encrypted_dir if isinstance(mount, GocryptfsMountConfig) else path
    match creation.kind:
        case CreationKind.READY:
            return f"would create the encrypted folder {folder}:"
        case CreationKind.UNFINISHED:
            return (
                "the script was stopped before the folder was done. It would start"
                f" {folder} over:"
            )
        case CreationKind.NOT_EMPTY:
            held = (
                f"{folder} holds files"
                if folder == path
                else f"{folder} or {path} holds files, and both have to be empty"
            )
            return (
                f"{held}. Those that are there already cannot be encrypted: move them"
                " away, then into the volume once it is mounted"
            )
        case CreationKind.NOT_ATTACHED:
            return (
                f"there is no folder {PurePosixPath(folder).parent} to put the"
                " encrypted one in. Create it or, if it is on a drive, mount that first"
            )
        case _:
            return None


def folder_steps(volume: Volume, mount: FolderMount) -> list[str]:
    """Return what the script does to create the folder of *volume*."""
    if isinstance(mount, FscryptMountConfig):
        return [
            "turn on encryption in the filesystem around it, if it is not",
            "have the filesystem encrypt what is put in it, with fscrypt",
        ]
    return [
        "have gocryptfs encrypt what is put in it",
        f"create {volume.path}, where the files show decrypted",
    ]
