"""Render what ``disks add`` made of a disk, as text and JSON."""

from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path

from nbkp.disks.add import Addition, AdditionKind
from nbkp.disks.output.check import describe_contents


def describe_refusal(addition: Addition) -> str:
    """Return why the disk cannot be described, and what to do about it."""
    held = describe_contents(addition.contents)
    match addition.kind:
        case AdditionKind.EXISTING | AdditionKind.NEW:
            return ""
        case AdditionKind.NOT_ATTACHED:
            return "there is no such disk. `nbkp disks list` shows those that are there"
        case AdditionKind.HOLDS_SYSTEM:
            return "the host runs from this disk"
        case AdditionKind.ALREADY_DESCRIBED:
            volumes = ", ".join(addition.volumes)
            return (
                f"it is the drive of {volumes} already. `nbkp disks detect --write`"
                " adds what its config leaves out"
            )
        case AdditionKind.NO_LASTING_NAME:
            return (
                "it has no name in /dev/disk/by-id, and another disk can have the name"
                " of this one the next time"
            )
        case AdditionKind.SEVERAL:
            return (
                f"it holds several volumes: {held}. Add each to the config with its"
                " `device-uuid`. `nbkp disks detect --write` then adds the rest."
                " To erase the disk instead, use --new"
            )
        case AdditionKind.NOT_RECOGNIZED:
            return (
                f"nbkp does not know what it holds: {held}. A VeraCrypt volume looks"
                " like that: add it to the config by hand. To erase the disk instead,"
                " use --new"
            )
        case AdditionKind.NO_UUID:
            return f"it holds {held}, which has no UUID that the config can name it by"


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
    encrypted = addition.mount is not None and addition.mount.encryption is not None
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
