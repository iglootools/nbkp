"""Render what ``disks create-script`` would do, as text and JSON."""

from dataclasses import asdict
from pathlib import PurePosixPath
from uuid import uuid4

from rich.text import Text

from nbkp.config import (
    DriveConfig,
    FscryptMountConfig,
    GocryptfsMountConfig,
    MountConfig,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    Volume,
    image_of,
)
from nbkp.disks.creation import CREATABLE, Creation, CreationKind
from nbkp.disks.output.check import describe_contents, describe_problem
from nbkp.disks.output.create_folders import folder_steps, folder_summary
from nbkp.disks.output.create_on_mac import mac_steps, mac_summary
from nbkp.disks.probing import ProbeProblem
from nbkp.mountengine.udisks.device import LogicalVolumeDevice
from nbkp.mountengine.udisks.drive_layout import (
    FORMATS,
    CreationProblem,
    CreationProblemKind,
    is_quick_to_guess,
)
from nbkp.policy import Severity
from nbkp.theme import severity_style, severity_symbol


def format_creation(creation: Creation, volume: Volume, name: str) -> Text:
    """Return the lines for one *volume*: its *name*, then what would be done."""
    mount = volume.mount
    assert mount is not None  # noqa: S101 -- what is planned
    severity = _SEVERITY[creation.kind]
    lines = [
        Text(name, "bold"),
        Text.assemble(
            "  ",
            (severity_symbol(severity), severity_style(severity)),
            f" {_summary(creation, volume, mount)}",
        ),
    ]
    if creation.kind in CREATABLE:
        lines += [Text(f"    {step}") for step in (_steps_of(creation, volume, mount))]
        if isinstance(mount, UdisksMountConfig) and is_quick_to_guess(mount):
            style = severity_style(Severity.WARNING)
            lines.append(Text(f"    {_WEAK}", style))
    return Text("\n").join(lines)


def creation_json(creation: Creation) -> dict[str, object]:
    """Return the ``-o json`` entry of one volume."""
    return {
        "volume": creation.volume_slug,
        "status": creation.kind,
        "problem": asdict(creation.problem) if creation.problem is not None else None,
        "contents": [asdict(device) for device in creation.contents],
        "others": list(creation.others),
    }


_SEVERITY = {
    CreationKind.EXISTS: Severity.OK,
    CreationKind.READY: Severity.OK,
    CreationKind.UNFINISHED: Severity.WARNING,
    CreationKind.HOLDS_DATA: Severity.WARNING,
    CreationKind.WOULD_DESTROY_DATA: Severity.ERROR,
    CreationKind.NOT_ALL_CHOSEN: Severity.ERROR,
    CreationKind.PARTLY_THERE: Severity.ERROR,
    CreationKind.INCOMPLETE: Severity.ERROR,
    CreationKind.NOT_ATTACHED: Severity.ERROR,
    CreationKind.NOT_EMPTY: Severity.ERROR,
    CreationKind.NOT_READ: Severity.ERROR,
}

_WEAK = (
    "weak-key-derivation is set: the passphrase will be easy to guess. Use it for"
    " tests only"
)


def _image_summary(creation: Creation, image: str) -> str | None:
    """Return what is particular to a disk image, ``None`` for the rest."""
    others = ", ".join(creation.others)
    then = f"then, along with {others}:" if creation.others else "then:"
    match creation.kind:
        case CreationKind.READY:
            return f"would create the image {image}, {then}"
        case CreationKind.UNFINISHED:
            return (
                "the script was stopped before the image was done. It would start"
                f" {image} over:"
            )
        case CreationKind.NOT_ALL_CHOSEN:
            return (
                f"{image} also holds {others}. nbkp creates an image as a whole:"
                f" choose {'it' if len(creation.others) == 1 else 'them'} too"
            )
        case CreationKind.NOT_ATTACHED:
            return (
                f"there is no folder {PurePosixPath(image).parent} to put the image in."
                " Create it or, if it is on a drive, mount that first"
            )
        case _:
            return None


def _steps_of(creation: Creation, volume: Volume, mount: MountConfig) -> list[str]:
    has_others = bool(creation.others)
    match mount:
        case UdisksMountConfig():
            return _steps(mount, has_others=has_others)
        case GocryptfsMountConfig() | FscryptMountConfig():
            return folder_steps(volume, mount)
        case _:
            return mac_steps(volume, mount, has_others=has_others)


def _summary(creation: Creation, volume: Volume, mount: MountConfig) -> str:
    if isinstance(mount, GocryptfsMountConfig | FscryptMountConfig):
        return folder_summary(creation, volume, mount) or _other_summary(creation, None)
    image = image_of(mount)
    particular = (
        _image_summary(creation, image)
        if image is not None
        else mac_summary(creation, mount)
        if not isinstance(mount, UdisksMountConfig)
        else None
    )
    if particular is not None:
        return particular
    disk = mount.drive.disk if isinstance(mount.drive, DriveConfig) else None
    return _other_summary(creation, disk)


def _other_summary(creation: Creation, disk: str | None) -> str:
    others = ", ".join(creation.others)
    then = f"then, along with {others}:" if creation.others else "then:"
    match creation.kind:
        case CreationKind.EXISTS:
            return "already there"
        case CreationKind.READY:
            return f"would ERASE {disk}, which looks blank, {then}"
        case CreationKind.UNFINISHED:
            return (
                "the script was stopped before the drive was done. It would ERASE"
                f" {disk} and start over:"
            )
        case CreationKind.HOLDS_DATA:
            held = describe_contents(creation.contents)
            return f"would ERASE {disk}, which holds {held}, {then}"
        case CreationKind.WOULD_DESTROY_DATA:
            return (
                f"{disk} holds {describe_contents(creation.contents)}. If all of it"
                f" can go, add {_options('--destroy-data', creation)}"
            )
        case CreationKind.NOT_ALL_CHOSEN:
            return (
                f"{disk} is also the disk of {others}. nbkp creates a disk as a whole:"
                f" choose {'it' if len(creation.others) == 1 else 'them'} too"
            )
        case CreationKind.PARTLY_THERE:
            return (
                f"{disk} already holds {others}. nbkp creates a disk as a whole, and"
                " adds nothing to one: create this volume by hand"
            )
        case CreationKind.NOT_ATTACHED:
            return f"{disk} is not attached"
        case CreationKind.INCOMPLETE | CreationKind.NOT_READ | CreationKind.NOT_EMPTY:
            match creation.problem:
                case ProbeProblem() as problem:
                    return describe_problem(problem)
                case CreationProblem() as problem:
                    return _problem(problem)
                case None:
                    return "it cannot be created"


def _problem(problem: CreationProblem) -> str:
    match problem.kind:
        case CreationProblemKind.NO_DISK:
            return "its config does not say which disk to use: add it under `drive`"
        case CreationProblemKind.NO_SIZE:
            return (
                "its config does not say how large it is to be: add a size under"
                " `drive`, such as `size: 100GiB`"
            )
        case CreationProblemKind.UNSUPPORTED_IMAGE:
            return f"nbkp creates images whose name ends in one of {problem.value}"
        case CreationProblemKind.SHARED_NOT_APFS:
            return (
                "only APFS volumes can share an image, or have a"
                f" `volume-passphrase-id`, and its filesystem is {problem.value}"
            )
        case CreationProblemKind.SEVERAL_IN_VERACRYPT:
            return (
                "nbkp creates a VeraCrypt volume with a single volume in it. Create it"
                " with one, then partition it yourself"
            )
        case CreationProblemKind.NO_FILESYSTEM:
            return (
                "its config does not say how to format it: add a filesystem under"
                f" `drive`, one of {', '.join(FORMATS)}"
            )
        case CreationProblemKind.UNSUPPORTED_FILESYSTEM:
            return (
                f"nbkp cannot format a drive as {problem.value}, only as"
                f" {', '.join(FORMATS)}"
            )
        case CreationProblemKind.NO_UUID:
            return f"choose the UUID it will have, such as `device-uuid: {uuid4()}`"
        case CreationProblemKind.NEEDS_PARTITION_UUID:
            return (
                f"{problem.value} has no full UUID: choose one for the partition"
                f" instead, such as `partition-uuid: {uuid4()}`"
            )
        case CreationProblemKind.NEEDS_FILESYSTEM_UUID:
            return (
                f"{problem.value} has no full UUID, which a volume in an image, or a"
                " partition in an encrypted volume, is found by: choose another"
                " filesystem"
            )
        case CreationProblemKind.PARTITION_UUID_OF_MBR:
            return (
                f"{problem.value} is a partition of an MBR disk, and nbkp creates a"
                f" GPT: choose a full UUID, such as `partition-uuid: {uuid4()}`"
            )
        case CreationProblemKind.SEVERAL_WITHOUT_SIZE:
            return (
                f"only one of {problem.value} can take what is left: add a `size` under"
                " `drive` to the others"
            )
        case CreationProblemKind.PARTITION_DIFFERS:
            return (
                f"{problem.value} are in the same partition: give them the same"
                " encryption, partition-label and encryption-label, and either a"
                " logical-volume of the same group or a volume-uuid each"
            )
        case CreationProblemKind.FSCRYPT_FILESYSTEM:
            return (
                f"nbkp creates a folder for fscrypt on ext4, and this one is to be on"
                f" {problem.value}. Use engine gocryptfs there, or an encrypted disk"
                " image"
            )
        case CreationProblemKind.OTHER_VOLUME:
            return f"{problem.value}, on the same disk, cannot be created"
        case CreationProblemKind.LABEL_TOO_LONG:
            return f"the label {problem.value!r} is longer than {problem.limit} bytes"


def _steps(mount: UdisksMountConfig, *, has_others: bool) -> list[str]:
    drive = mount.drive
    if drive is None:
        return []
    size = f" of {drive.size}" if drive.size is not None else ""
    partition = f"create one partition{size if mount.inner_volume is None else ''}"
    inner = LogicalVolumeDevice.of(mount)
    has_partition = (
        mount.image is None
        or mount.partition_uuid is not None
        or drive.partition_label is not None
        or (has_others and mount.inner_volume is None)
    )
    return [
        f"{partition}{_named(drive.partition_label)}"
        if has_partition
        else f"make it large enough for {drive.size}",
        *(
            [f"encrypt it with {_encryption(mount)}{_named(drive.encryption_label)}"]
            if mount.encryption is not None
            else []
        ),
        *(
            [f"create the logical volume {inner.label}{size} in it"]
            if inner is not None
            else []
        ),
        *([f"create a partition{size} in it"] if mount.volume_uuid is not None else []),
        f"format it as {drive.filesystem}{_named(drive.filesystem_label)}",
    ]


def _encryption(mount: UdisksMountConfig) -> str:
    return (
        "VeraCrypt"
        if isinstance(mount.encryption, VeraCryptEncryptionConfig)
        else "LUKS"
    )


def _options(option: str, creation: Creation) -> str:
    """Return *option* for each volume on the disk."""
    return " ".join(f"{option} {v}" for v in (creation.volume_slug, *creation.others))


def _named(label: str | None) -> str:
    return f", named {label}" if label is not None else ""
