"""Finding what the config leaves out of its drives, and writing it there."""

from collections.abc import Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum, auto
from pathlib import Path
from typing import cast

from ruamel.yaml.comments import CommentedMap

from nbkp.config import (
    Config,
    DriveConfig,
    LuksEncryptionConfig,
    UdisksMountConfig,
    Volume,
    VolumeSlug,
    is_short_uuid,
)
from nbkp.disks.configfile import EditTextFn, rewrite_files
from nbkp.disks.probing import ProbeProblem, linux_drives, probe_drive
from nbkp.mountengine.comparison import BlockDevice
from nbkp.mountengine.udisks.drive import (
    DriveDescription,
    describe_drive,
    find_drive,
    identify,
)
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.yamledit import YamlEditError, edit_yaml


class DetectionKind(StrEnum):
    """Whether the UUID of a drive was found and, if not, why."""

    FOUND = auto()
    KNOWN = auto()
    """The config has it."""
    AWAY = auto()
    """The config has it, and the drive could not be read to say more of it."""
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

    volume_slug: VolumeSlug
    kind: DetectionKind
    key: str | None = None
    """The config key that the UUID goes to."""
    uuid: str | None = None
    devices: tuple[BlockDevice, ...] = ()
    """The one found, or those that fit."""
    contents: tuple[BlockDevice, ...] = ()
    """What the disk holds, when nothing fits."""
    problem: ProbeProblem | None = None
    described: Mapping[str, str] = field(default_factory=dict[str, str])
    """What the drive says, for the keys that `drive` leaves out."""
    is_locked: bool = False
    """Whether some of them do not show, as the volume is locked."""

    @property
    def lacks_uuid(self) -> bool:
        """Return whether the config has no UUID, and none was found."""
        return self.kind not in {
            DetectionKind.FOUND,
            DetectionKind.KNOWN,
            DetectionKind.AWAY,
        }

    @property
    def is_news(self) -> bool:
        """Return whether there is anything to add to the config."""
        return bool(self.added_keys)

    @property
    def added_keys(self) -> tuple[str, ...]:
        """Return the keys that it adds to the config."""
        found = (self.key,) if self.key is not None and self.uuid is not None else ()
        return (*found, *self.described)


def detect_drives(
    config: Config,
    resolved: ResolvedEndpoints,
    names: list[VolumeSlug] | None = None,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> list[Detection]:
    """
    Look for what the config leaves out: the UUID of a drive, and what `drive` can say.

    There is none for a drive that the config describes as a whole.
    """
    return [
        _describe(volume, mount, resolved, run)
        if mount.is_set_up
        else _detect(volume, mount, resolved, run)
        for volume, mount in linux_drives(config, resolved, names)
        if not mount.is_set_up or _missing(mount)
    ]


def _missing(mount: UdisksMountConfig) -> list[str]:
    """Return the keys of `drive` that say what the drive is, and are not there."""
    drive = mount.drive or DriveConfig()
    fields = {
        "disk": drive.disk,
        "partition-label": drive.partition_label,
        **(
            {"encryption-label": drive.encryption_label}
            if isinstance(mount.encryption, LuksEncryptionConfig)
            else {}
        ),
        "filesystem": drive.filesystem,
        "filesystem-label": drive.filesystem_label,
    }
    return [key for key, value in fields.items() if value is None]


def _describe(
    volume: Volume,
    mount: UdisksMountConfig,
    resolved: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> Detection:
    """Return what to add under `drive`, for a drive that the config can find."""
    found = probe_drive(
        volume,
        lambda: describe_drive(volume, mount, resolved, run=run),
    )
    match found:
        case ProbeProblem():
            return Detection(volume.slug, DetectionKind.AWAY, problem=found)
        case None:
            return Detection(volume.slug, DetectionKind.AWAY)
        case DriveDescription(drive=drive, is_locked=is_locked):
            says = drive.model_dump(by_alias=True, exclude_none=True)
            described = {key: says[key] for key in _missing(mount) if key in says}
            return Detection(
                volume.slug,
                DetectionKind.KNOWN,
                described=described,
                is_locked=is_locked,
            )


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
            key, uuid = identify(device, encrypted=mount.encryption is not None)
            if uuid is None:
                return Detection(slug, DetectionKind.NO_UUID, devices=(device,))
            named = mount.model_copy(update={key.replace("-", "_"): uuid})
            read = _describe(volume, named, resolved, run)
            # The config refuses a short ID without it, also when reading the drive a
            # second time failed.
            needed = (
                {"filesystem": device.filesystem}
                if is_short_uuid(uuid) and "filesystem" in _missing(mount)
                else {}
            )
            return replace(
                read,
                kind=DetectionKind.FOUND,
                described={**read.described, **needed},
                key=key,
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


def write_detections(
    detections: Sequence[Detection],
    paths: Mapping[VolumeSlug, Path],
) -> None:
    """
    Add what was found of each volume to the file that defines it, one of *paths*.

    The rest of each file keeps its values and comments. Raises
    :class:`~nbkp.disks.configfile.DisksFileError`.
    """
    rewrite_files(
        {
            path: _addition([d for d in detections if paths[d.volume_slug] == path])
            for path in dict.fromkeys(paths[d.volume_slug] for d in detections)
        },
    )


def _addition(detections: Sequence[Detection]) -> EditTextFn:
    """Return the edit that adds *detections* to the file of their volumes."""

    def edit(document: MutableMapping[str, object]) -> bool:
        for detection in detections:
            mount = _mount_of(document["volumes"], detection.volume_slug)
            _add_described(mount, detection.described)
            if detection.uuid is not None:
                _add_first(mount, str(detection.key), detection.uuid)
        return bool(detections)

    return lambda text: edit_yaml(text, edit)


def _mount_of(volumes: object, slug: VolumeSlug) -> MutableMapping[str, object]:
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
    _insert(mount, 1 if "engine" in mount else 0, key, value)


def _add_described(
    mount: MutableMapping[str, object],
    described: Mapping[str, str],
) -> None:
    """Add *described* to the `drive` section, and the section if there is none."""
    if not described:
        return
    match mount.get("drive"):
        case MutableMapping() as section:
            drive = cast("MutableMapping[str, object]", section)
            # Before the others: a comment that follows the section goes with the last.
            for key, value in reversed(list(described.items())):
                _insert(drive, 0, key, value)
        case _:
            mount.pop("drive", None)
            _insert(mount, len(mount) - 1, "drive", dict(described))


def _insert(
    mapping: MutableMapping[str, object],
    position: int,
    key: str,
    value: object,
) -> None:
    match mapping:
        case CommentedMap():
            mapping.insert(max(position, 0), key, value)
        case _:
            mapping[key] = value
