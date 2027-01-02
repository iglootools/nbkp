"""Describe the drive of a volume, for a person to recognize it, as text and JSON."""

from collections.abc import Iterator
from dataclasses import asdict

from rich.text import Text

from nbkp.disks.output import human_size
from nbkp.identity.look import VolumeDrive
from nbkp.mountengine.comparison import BlockDevice


def describe_drive(drive: VolumeDrive | None) -> list[Text]:
    """Return the lines to have below the name of a volume, none without *drive*."""
    return (
        [Text(f"    {said}", "dim") for said in _facts(drive)]
        if drive is not None
        else []
    )


def _facts(drive: VolumeDrive) -> Iterator[str]:
    if drive.devices:
        yield f"on {_disk(drive.devices[0])}"
        yield ", ".join(_filesystem(drive))
        yield f"mounted at {_mountpoint(drive)}{_space(drive)}"
    else:
        yield f"on {drive.location}{_space(drive)}"
    yield _folders(drive)


def _disk(disk: BlockDevice) -> str:
    known = [
        *([disk.model.strip()] if disk.model is not None else []),
        *([human_size(disk.size)] if disk.size is not None else []),
    ]
    return f"{disk.path} ({', '.join(known)})" if known else disk.path


def _filesystem(drive: VolumeDrive) -> Iterator[str]:
    device = drive.devices[-1]
    yield device.filesystem or "a filesystem that nbkp does not recognize"
    if device.encrypted or any(d.type == "crypt" for d in drive.devices):
        yield "encrypted"
    if device.label is not None:
        yield f"label {device.label}"
    if device.uuid is not None:
        yield f"UUID {device.uuid}"
    partition = next(
        (d.partition_label for d in drive.devices if d.partition_label is not None),
        None,
    )
    if partition is not None:
        yield f"partition {partition}"


def _mountpoint(drive: VolumeDrive) -> str:
    return drive.location.removeprefix(f"{drive.devices[-1].path} ")


def _space(drive: VolumeDrive) -> str:
    return f", {human_size(drive.free)} free of {human_size(drive.size)}"


def _folders(drive: VolumeDrive) -> str:
    more = ", …" if drive.has_more_folders else ""
    return (
        f"has the folders {', '.join(drive.folders)}{more}"
        if drive.folders
        else "has no folder"
    )


def drive_json(drive: VolumeDrive | None) -> dict[str, object] | None:
    """Return the ``-o json`` entry for *drive*."""
    return {**asdict(drive)} if drive is not None else None
