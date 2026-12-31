"""Whether each drive is what the config says, as ``disks check`` reports it."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum, auto

from nbkp.config import (
    ApfsMountConfig,
    Config,
    MountConfig,
    SshEndpointSlug,
    UdisksMountConfig,
    Volume,
    VolumeSlug,
)
from nbkp.disks.probing import ProbeProblem, by_host, linux_volumes, probe_drive
from nbkp.disks.selection import lifecycle_volumes
from nbkp.mountengine.comparison import CheckOutcome, FieldCheck
from nbkp.mountengine.engines import engine_of
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.udisks.drive_script import generate_check_script
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints


class DriveCheckKind(StrEnum):
    """Whether the drive of a volume was compared with the config and, if not, why."""

    CHECKED = auto()
    NOT_ATTACHED = auto()
    NOT_SET_UP = auto()
    """The config has no UUID to find it by yet."""
    UNREACHABLE = auto()
    TOOL_NOT_INSTALLED = auto()
    PROBE_FAILED = auto()


@dataclass(frozen=True)
class DriveCheck:
    """What ``disks check`` found of the drive of one volume."""

    volume_slug: VolumeSlug
    kind: DriveCheckKind
    fields: tuple[FieldCheck, ...] = ()
    detail: str | None = None
    """The error, or the name of the missing tool."""


def check_drives(
    config: Config,
    resolved: ResolvedEndpoints,
    names: list[VolumeSlug] | None = None,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> list[DriveCheck]:
    """Compare the drive of each volume that nbkp mounts with the config."""
    return [
        _check(volume, mount, resolved, run)
        for _slug, volume, mount in lifecycle_volumes(config, resolved, names)
    ]


def read_drive(
    volume: Volume,
    resolved: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> DriveCheck | None:
    """
    Compare the drive of *volume* with the config, ``None`` when there is no such drive.

    That is a volume that nbkp does not mount, or a drive that is not set up yet. Raises
    when the host cannot be reached.
    """
    mount = volume.mount
    if mount is None or not _is_set_up(mount):
        return None
    try:
        return _compared(volume, engine_of(mount).compare(volume, resolved, run=run))
    except DeviceProbeError as e:
        return DriveCheck(volume.slug, DriveCheckKind.PROBE_FAILED, detail=str(e))


def check_scripts(
    config: Config,
    resolved: ResolvedEndpoints,
    names: list[VolumeSlug] | None = None,
) -> dict[SshEndpointSlug, str]:
    """
    Return, by host, a script that makes the same checks there without nbkp.

    A host is the SSH endpoint it is reached by, or ``localhost``.
    """
    drives = [
        (volume, (volume.slug, mount))
        for volume, mount in linux_volumes(config, resolved, names)
        if mount.is_set_up
    ]
    return {
        host: generate_check_script(there)
        for host, there in by_host(drives, resolved).items()
    }


def check_failed(checks: Sequence[DriveCheck]) -> bool:
    """
    Return whether a drive is not what the config says, or could not be read.

    A drive or a host that is not there is not a failure: nothing contradicts the
    config.
    """
    return any(
        check.kind in {DriveCheckKind.PROBE_FAILED, DriveCheckKind.TOOL_NOT_INSTALLED}
        or any(field.outcome is CheckOutcome.MISMATCH for field in check.fields)
        for check in checks
    )


def _check(
    volume: Volume,
    mount: MountConfig,
    resolved: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> DriveCheck:
    if not _is_set_up(mount):
        return DriveCheck(volume.slug, DriveCheckKind.NOT_SET_UP)
    fields = probe_drive(
        volume,
        lambda: engine_of(mount).compare(volume, resolved, run=run),
    )
    match fields:
        case ProbeProblem(kind=kind, detail=detail):
            return DriveCheck(volume.slug, DriveCheckKind(kind), detail=detail)
        case _:
            return _compared(volume, fields)


def _is_set_up(mount: MountConfig) -> bool:
    return not isinstance(mount, UdisksMountConfig | ApfsMountConfig) or mount.is_set_up


def _compared(volume: Volume, fields: tuple[FieldCheck, ...] | None) -> DriveCheck:
    return (
        DriveCheck(volume.slug, DriveCheckKind.CHECKED, fields)
        if fields is not None
        else DriveCheck(volume.slug, DriveCheckKind.NOT_ATTACHED)
    )
