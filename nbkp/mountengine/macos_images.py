"""
The disk images that macOS has attached, and the volumes they hold.

macOS sees an open VeraCrypt volume as one of them.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from nbkp.mountengine.comparison import DriveField, FieldCheck, same
from nbkp.mountengine.macos import (
    RunFn,
    VolumeProblem,
    is_encrypted,
    read_info,
    read_plist,
)
from nbkp.mountengine.results import ImageVolume, LifecycleFailure, MountFailureKind

_EFI_PARTITION = "EFI"
"""The ``Content`` that ``diskutil`` gives of an EFI system partition."""

READS_TO_MISS = 4
"""How often an image has to be left out of the list to count as not attached."""


@dataclass(frozen=True)
class AttachedImage:
    """A disk image that macOS has attached, whoever attached it."""

    path: str
    devices: tuple[str, ...]
    """The disk of the image, then its partitions and what they hold."""
    mountpoints: Mapping[str, str]
    """Where what it holds is mounted, by device."""
    encrypted: bool = False


@dataclass(frozen=True)
class AttachedVolume:
    """A volume in an attached image."""

    device: str
    """What ``diskutil`` mounts and unmounts."""
    uuid: str | None
    name: str
    locked: bool
    mountpoint: str | None = None
    encrypted: bool = False
    """Whether it is by itself, whatever its image is."""


def read_attached_images(run: RunFn) -> list[AttachedImage]:
    """
    Return the disk images that are attached.

    Never from ``diskutil image info``, which opens the image it describes, and so asks
    for its passphrase in a dialog. Raises :class:`DeviceProbeError` when they cannot be
    read.

    To look for one image, use :func:`find_attached_image`: the list can lack it.
    """
    listed = read_plist(["hdiutil", "info", "-plist"], run)
    # An entity has no device while its image is being attached or detached, which
    # another program may be doing at any time.
    entities_by_path = {
        image["image-path"]: (
            image.get("image-encrypted") is True,
            [
                entity
                for entity in image.get("system-entities", [])
                if entity.get("dev-entry")
            ],
        )
        for image in listed.get("images", [])
        if image.get("image-path")
    }
    return [
        AttachedImage(
            path=path,
            devices=tuple(e["dev-entry"] for e in entities),
            mountpoints={
                e["dev-entry"]: e["mount-point"]
                for e in entities
                if e.get("mount-point")
            },
            encrypted=encrypted,
        )
        for path, (encrypted, entities) in entities_by_path.items()
        if entities
    ]


def find_attached_image(
    wanted: Callable[[AttachedImage], bool],
    run: RunFn,
) -> AttachedImage | None:
    """
    Return the attached image that is *wanted*, ``None`` when there is none.

    macOS leaves out images that are attached, without an error, while another one is
    being attached or detached. The next reading has them again, so there is no need to
    wait in between. See "Retries" in docs/internals.md. Raises
    :class:`DeviceProbeError` when they cannot be read.
    """
    return next(
        (
            image
            for _ in range(READS_TO_MISS)
            for image in read_attached_images(run)
            if wanted(image)
        ),
        None,
    )


def find_volume(
    image: AttachedImage,
    path: str,
    uuid: str | None,
    run: RunFn,
) -> AttachedVolume | VolumeProblem:
    """
    Return the volume *uuid* of the image at *path*, or its only one without a UUID.

    Raises :class:`DeviceProbeError` when they cannot be read.
    """
    volumes = _read_volumes(image, run)
    named = [v for v in volumes if uuid is None or _same_uuid(v.uuid, uuid)]
    held = tuple(ImageVolume(name=v.name, uuid=v.uuid) for v in volumes)
    match named:
        case [volume]:
            return volume
        case [] if uuid is None:
            # Never formatted, or in a way macOS cannot read: mounting it says so.
            return AttachedVolume(image.devices[-1], uuid=None, name="", locked=False)
        case []:
            return VolumeProblem(
                MountFailureKind.IMAGE_MISMATCH,
                LifecycleFailure(
                    image=path,
                    device_uuid=uuid,
                    other_device=read_info(str(uuid), run).get("DeviceNode"),
                    image_volumes=held,
                ),
            )
        case _:
            return VolumeProblem(
                MountFailureKind.VOLUME_UUID_MISSING,
                LifecycleFailure(image=path, image_volumes=held),
            )


def compare_uuid(found: AttachedVolume | VolumeProblem, uuid: str) -> FieldCheck:
    """Compare the volume *found* in an image with the *uuid* of the config."""
    match found:
        case AttachedVolume():
            return same(DriveField.VOLUME_UUID, uuid, uuid)
        case VolumeProblem(failure=failure):
            held = ", ".join(
                f"{v.name} ({v.uuid})" for v in failure.image_volumes or ()
            )
            return same(DriveField.VOLUME_UUID, uuid, held or None)


def _read_volumes(image: AttachedImage, run: RunFn) -> list[AttachedVolume]:
    infos = [(device, read_info(device, run)) for device in image.devices]
    # The disk, its partition table and an APFS container have neither. What is mounted
    # is a volume, also when diskutil fails to describe it. By device and not by UUID,
    # which a copy of the image has too.
    return [
        AttachedVolume(
            device=device,
            uuid=info.get("VolumeUUID"),
            name=str(info.get("VolumeName") or ""),
            locked=info.get("Locked") is True,
            mountpoint=image.mountpoints.get(device),
            encrypted=is_encrypted(info),
        )
        for device, info in infos
        # macOS adds one to a large image and may format it, but nobody backs it up.
        if info.get("Content") != _EFI_PARTITION
        and (
            info.get("VolumeUUID")
            or info.get("FilesystemType")
            or device in image.mountpoints
        )
    ]


def _same_uuid(one: str | None, other: str) -> bool:
    return one is not None and one.lower() == other.lower()
