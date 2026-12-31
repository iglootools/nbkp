"""What ``disks create-script`` says about an encrypted folder."""

from pathlib import PurePosixPath

from nbkp.config import GocryptfsMountConfig, Volume
from nbkp.disks.creation import Creation, CreationKind


def folder_summary(
    creation: Creation,
    volume: Volume,
    mount: GocryptfsMountConfig,
) -> str | None:
    """Return what is particular to an encrypted folder, ``None`` for the rest."""
    folder = mount.encrypted_dir
    match creation.kind:
        case CreationKind.READY:
            return f"would create the encrypted folder {folder}:"
        case CreationKind.UNFINISHED:
            return (
                "the script was stopped before the folder was done. It would start"
                f" {folder} over:"
            )
        case CreationKind.NOT_EMPTY:
            return (
                f"{folder} and {volume.path} have to be empty, or not there, and one"
                " of them holds files. nbkp encrypts no file that is there already:"
                " move them away, then into the volume once it is mounted"
            )
        case CreationKind.NOT_ATTACHED:
            return (
                f"there is no folder {PurePosixPath(folder).parent} to put the"
                " encrypted one in. Create it or, if it is on a drive, mount that first"
            )
        case _:
            return None


def folder_steps(volume: Volume) -> list[str]:
    """Return what the script does to create the folder of *volume*."""
    return [
        "have gocryptfs encrypt what is put in it",
        f"create {volume.path}, where the files show decrypted",
    ]
