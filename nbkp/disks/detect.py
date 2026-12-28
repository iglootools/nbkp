"""Finding the UUIDs that the config does not have yet, and writing them to it."""

import shutil
from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path
from typing import cast

from ruamel.yaml.comments import CommentedMap

from nbkp.config import (
    DISKS_FILE,
    Config,
    UdisksMountConfig,
    Volume,
    is_full_uuid,
    is_partition_uuid,
)
from nbkp.disks.probing import ProbeProblem, linux_drives, probe_drive
from nbkp.mountengine.comparison import BlockDevice
from nbkp.mountengine.udisks.drive import find_drive
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.yamledit import YamlEditError, edit_yaml


class DetectionKind(StrEnum):
    """Whether the UUID of a drive was found and, if not, why."""

    FOUND = auto()
    SEVERAL = auto()
    """Several fit what the config says."""
    NOTHING_FITS = auto()
    """Its disk is attached, and holds no such volume."""
    NO_UUID = auto()
    """It is there, and has no UUID that the config can name it by."""
    NOT_ATTACHED = auto()
    NOT_READ = auto()


@dataclass(frozen=True)
class Detection:
    """What ``disks detect`` found of the drive of one volume."""

    volume_slug: str
    kind: DetectionKind
    key: str | None = None
    """The config key that the UUID goes to."""
    uuid: str | None = None
    devices: tuple[BlockDevice, ...] = ()
    """The one found, or those that fit."""
    contents: tuple[BlockDevice, ...] = ()
    """What the disk holds, when nothing fits."""
    problem: ProbeProblem | None = None


class DetectionWriteError(Exception):
    """The UUIDs cannot be written to the config."""


def detect_drives(
    config: Config,
    resolved: ResolvedEndpoints,
    names: list[str] | None = None,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> list[Detection]:
    """Look for the drives whose UUID the config does not have."""
    return [
        _detect(volume, mount, resolved, run)
        for volume, mount in linux_drives(config, resolved, names)
        if not mount.is_set_up
    ]


def _detect(
    volume: Volume,
    mount: UdisksMountConfig,
    resolved: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> Detection:
    slug = volume.slug
    found = probe_drive(volume, lambda: find_drive(volume, mount, resolved, run=run))
    if isinstance(found, ProbeProblem):
        return Detection(slug, DetectionKind.NOT_READ, problem=found)
    match found.devices:
        case [device]:
            key, uuid = _identify(device, encrypted=mount.encryption is not None)
            return Detection(
                slug,
                DetectionKind.FOUND if uuid is not None else DetectionKind.NO_UUID,
                key=key if uuid is not None else None,
                uuid=uuid,
                devices=(device,),
            )
        case []:
            return Detection(
                slug,
                DetectionKind.NOTHING_FITS
                if found.attached
                else DetectionKind.NOT_ATTACHED,
                contents=found.contents,
            )
        case several:
            return Detection(slug, DetectionKind.SEVERAL, devices=several)


def _identify(device: BlockDevice, *, encrypted: bool) -> tuple[str, str | None]:
    """Return the config key to find *device* by, and its value if it has one."""
    if device.uuid is not None and is_full_uuid(device.uuid):
        return "device-uuid", device.uuid
    # exFAT and FAT only have a short id.
    usable = not encrypted and is_partition_uuid(device.partition_uuid or "")
    return "partition-uuid", device.partition_uuid if usable else None


def write_detections(directory: Path, detections: Sequence[Detection]) -> Path:
    """
    Add the UUIDs that were found to ``disks.yaml`` in *directory*, and return its path.

    The rest of the file keeps its values and comments. Raises
    :class:`DetectionWriteError`, with the file as it was.
    """
    found = {d.volume_slug: (d.key, d.uuid) for d in detections if d.uuid is not None}

    def edit(document: MutableMapping[str, object]) -> bool:
        volumes = document["volumes"]
        for slug, (key, uuid) in found.items():
            _add_first(_mount_of(volumes, slug), str(key), str(uuid))
        return bool(found)

    # Resolved, as the config is often a link into a repository of dotfiles.
    path = (directory / DISKS_FILE).resolve()
    try:
        after = edit_yaml(path.read_bytes().decode(), edit)
        written = path.with_name(f"{path.name}.nbkp")
        written.write_bytes(after.encode())
        shutil.copymode(path, written)
        written.replace(path)
    except (OSError, UnicodeDecodeError, YamlEditError) as e:
        message = f"{path}: {e}"
        raise DetectionWriteError(message) from e
    return path


def _mount_of(volumes: object, slug: str) -> MutableMapping[str, object]:
    match volumes:
        case Mapping():
            volume = cast("Mapping[str, object]", volumes)[slug]
            match volume:
                case {"mount": MutableMapping() as mount}:
                    return cast("MutableMapping[str, object]", mount)
    message = f"volume {slug} has no mount section of its own"
    raise YamlEditError(message)


def _add_first(mount: MutableMapping[str, object], key: str, value: str) -> None:
    """Add *key* after the engine, where the examples have it."""
    match mount:
        case CommentedMap():
            mount.insert(1 if "engine" in mount else 0, key, value)
        case _:
            mount[key] = value
