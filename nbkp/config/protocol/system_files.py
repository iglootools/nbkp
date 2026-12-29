"""
What operating systems leave on a drive for themselves, which syncs leave out.

Only what a system makes on its own, to show or manage the drive. What an application
leaves, such as an editor's swap file, may hold work that is nowhere else, and the
``._*`` files of macOS hold the tags and resource forks of the files beside them.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field

SystemFilesPreset = Literal["macos", "linux", "windows"]


@dataclass(frozen=True)
class SystemFiles:
    """
    Patterns, with the wildcards that rsync, rclone and ``find`` share.

    One that ends in ``/`` is a directory.
    """

    at_root: tuple[str, ...]
    """At the root of a volume only: elsewhere, the name is the user's to give."""
    anywhere: tuple[str, ...]


SYSTEM_FILES: Mapping[SystemFilesPreset, SystemFiles] = {
    "macos": SystemFiles(
        at_root=(
            ".CacheDeleteDiscardedCaches/",
            ".DocumentRevisions-V100/",
            ".PKInstallSandboxManager*/",
            ".Spotlight-V100/",
            ".TemporaryItems/",
            ".Trashes/",
            "._.Trashes",
            ".apdisk",
            ".fseventsd/",
            ".hotfiles.btree",
            "Network Trash Folder/",
            "Temporary Items/",
        ),
        anywhere=(".DS_Store", "._.DS_Store"),
    ),
    # With what a Synology or QNAP NAS, which runs Linux, keeps in its shares.
    "linux": SystemFiles(
        at_root=(
            "#recycle/",
            "#snapshot/",
            ".Trash/",
            ".Trash-*/",
            ".snapshots/",
            ".zfs/",
            "@Recycle/",
            "aquota.group",
            "aquota.user",
            "lost+found/",
        ),
        anywhere=(
            ".@__thumb/",
            ".directory",
            # What a program still has open once deleted, over FUSE and over NFS. The
            # name of the latter ends in 24 digits.
            ".fuse_hidden*",
            f".nfs{'?' * 24}",
            "@eaDir/",
        ),
    ),
    "windows": SystemFiles(
        at_root=(
            "$RECYCLE.BIN/",
            "System Volume Information/",
            "hiberfil.sys",
            "pagefile.sys",
            "swapfile.sys",
        ),
        anywhere=("Thumbs.db", "[Dd]esktop.ini", "ehthumbs*.db"),
    ),
}

SystemFilters = Annotated[
    list[SystemFilesPreset],
    Field(
        description=(
            "Whose [system files](#system-files) to leave out, before `filters` apply."
            " `[]`: none"
        ),
    ),
]
"""The type of the field that both syncs with filters have."""


def every_preset() -> list[SystemFilesPreset]:
    """Return the default: a drive may have been in any computer."""
    return [*SYSTEM_FILES]


def system_files_at_root(presets: Collection[SystemFilesPreset]) -> list[str]:
    """Return what *presets* leave out at the root of a volume."""
    return [name for preset in presets for name in SYSTEM_FILES[preset].at_root]


def system_files_anywhere(presets: Collection[SystemFilesPreset]) -> list[str]:
    """Return what *presets* leave out in every directory."""
    return [name for preset in presets for name in SYSTEM_FILES[preset].anywhere]
