"""What ``disks check`` finds wrong that is only a name, and the scripts that fix it."""

from collections.abc import Sequence

from nbkp.config import Config, SshEndpointSlug
from nbkp.disks.check import DriveCheck
from nbkp.disks.probing import by_host, linux_drives
from nbkp.mountengine.comparison import CheckOutcome, FieldCheck
from nbkp.mountengine.udisks.drive import UNFINISHED
from nbkp.mountengine.udisks.drive_fix import FIXABLE, generate_fix_script
from nbkp.remote.endpoints import ResolvedEndpoints


def fixable(check: DriveCheck) -> tuple[FieldCheck, ...]:
    """Return what is wrong with a drive that ``disks fix-script`` can change."""
    return tuple(field for field in _wrong(check) if _is_name(field))


def not_fixable(check: DriveCheck) -> tuple[FieldCheck, ...]:
    """Return what is wrong with a drive and is more than a name."""
    return tuple(field for field in _wrong(check) if not _is_name(field))


def _is_name(field: FieldCheck) -> bool:
    # That of a drive that is not finished says so, for `disks create-script`.
    return field.field in FIXABLE and field.found != UNFINISHED


def _wrong(check: DriveCheck) -> list[FieldCheck]:
    return [f for f in check.fields if f.outcome is CheckOutcome.MISMATCH]


def fix_scripts(
    config: Config,
    resolved: ResolvedEndpoints,
    checks: Sequence[DriveCheck],
) -> dict[SshEndpointSlug, str]:
    """Return, by host, the script that labels the drives with something to fix."""
    names = [check.volume_slug for check in checks if fixable(check)]
    drives = [
        (volume, (volume.slug, mount))
        for volume, mount in linux_drives(config, resolved, names)
    ]
    return {
        host: generate_fix_script(there)
        for host, there in by_host(drives, resolved).items()
    }
