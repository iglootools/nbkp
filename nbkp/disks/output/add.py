"""Render what ``disks add`` made of a disk, as text and JSON."""

from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path

from nbkp.disks.add import Addition, AdditionKind
from nbkp.disks.output.check import describe_contents
from nbkp.mountengine.engines import DriveEngineName


def describe_refusal(addition: Addition) -> str:
    """Return why the disk cannot be described, and what to do about it."""
    held = describe_contents(addition.contents)
    match addition.kind:
        case AdditionKind.EXISTING | AdditionKind.NEW:
            return ""
        case AdditionKind.NOT_ATTACHED:
            return (
                "there is no such disk. `nbkp disks status` shows those that no volume"
                " uses"
            )
        case AdditionKind.HOLDS_SYSTEM:
            return "the host runs from this disk"
        case AdditionKind.ALREADY_DESCRIBED:
            return (
                f"it is the drive of {', '.join(addition.volumes)} already"
                f"{_add_the_rest(addition.engine)}"
            )
        case AdditionKind.NO_LASTING_NAME:
            return (
                "it has no name in /dev/disk/by-id, and another disk can have the name"
                " of this one the next time"
            )
        case AdditionKind.SEVERAL:
            return f"it holds several volumes: {held}. {_add_each(addition.engine)}"
        case AdditionKind.NOT_RECOGNIZED:
            return (
                f"nbkp does not know what it holds: {held}. A VeraCrypt volume looks"
                " like that: add it to the config by hand. To erase the disk instead,"
                " use --new"
            )
        case AdditionKind.NO_UUID:
            return f"it holds {held}, which has no UUID that the config can name it by"
        case AdditionKind.NO_APFS_VOLUME:
            return (
                f"it holds {held}. On a Mac, nbkp only mounts the APFS volumes of a"
                " drive. To back up to this one, give a volume its `path` and leave out"
                " `mount`"
            )
        case AdditionKind.CREATED_ON_LINUX_ONLY:
            return (
                "nbkp only creates drives on Linux hosts. Erase it as APFS in Disk"
                " Utility, then run this again without --new"
            )


def _add_the_rest(engine: DriveEngineName) -> str:
    match engine:
        case "udisks":
            return ". `nbkp disks detect --write` adds what its config leaves out"
        case "apfs":
            return ""


def _add_each(engine: DriveEngineName) -> str:
    match engine:
        case "udisks":
            return (
                "Add each to the config with its `device-uuid`. `nbkp disks detect"
                " --write` then adds the rest. To erase the disk instead, use --new"
            )
        case "apfs":
            return "Add each to the config with its `volume-uuid`"


def addition_json(
    name: str,
    addition: Addition,
    entry: Mapping[str, object] | None,
    path: Path,
    *,
    written: bool,
) -> dict[str, object]:
    """Return what ``-o json`` prints, *path* being the file that the volume goes in."""
    return {
        "volume": name,
        "status": addition.kind,
        "config": entry,
        "contents": [asdict(device) for device in addition.contents],
        "described_by": addition.volumes,
        "file": str(path),
        "written": written,
    }


def describe_next(
    name: str,
    addition: Addition,
    path: Path,
    *,
    written: bool,
) -> list[str]:
    """Return the lines that follow the volume: what it is, and what to do next."""
    encrypted = addition.mount is not None and bool(
        addition.mount.unlock_passphrase_ids,
    )
    notes = [
        _origin(name, addition),
        f"The passphrase to store for it is {name}." if encrypted else None,
        (
            "Its filesystem does not show, as it is locked. Once the volume"
            " is in the config, `nbkp disks mount` unlocks it, and"
            " `nbkp disks detect --write` adds the rest."
            if addition.is_locked
            else None
        ),
    ]
    end = (
        f"Added {name} to {path} (new file)."
        if written
        else f"To add it to {path}, a new file, add --write."
    )
    return [*(note for note in notes if note is not None), "", end]


def _origin(name: str, addition: Addition) -> str:
    held = describe_contents(addition.contents)
    match addition:
        case Addition(kind=AdditionKind.NEW, contents=()):
            create = "nbkp disks create-script"
            return f"The drive is still to be created: see `{create}`."
        case Addition(kind=AdditionKind.NEW):
            create = f"nbkp disks create-script --destroy-data {name}"
            return (
                f"The drive is still to be created: see `{create}`. That erases {held}."
            )
        case _:
            return f"This is what the disk says. It holds {held}."
