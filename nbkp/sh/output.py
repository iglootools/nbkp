"""The messages ``nbkp sh`` prints on stderr while it writes a script."""

from collections.abc import Collection
from pathlib import Path

from nbkp.config import SyncSlug, VolumeSlug
from nbkp.lockfile import LOCK_FILE
from nbkp.sh.mountpoints import (
    DiscoveredMountpoints,
    MountpointErrorKind,
    UnresolvedMountpoint,
)
from nbkp.sh.script import UnsupportedEngineError, VolumeWithoutPathError


def format_relative_needs_output_file() -> str:
    """Return the usage error for ``--relative-src``/``--relative-dst`` alone."""
    return "Error: --relative-src/--relative-dst require --output-file"


def format_unresolved_mountpoint(reason: UnresolvedMountpoint) -> str:
    """Return why no mountpoint was found, worded to follow "because"."""
    match reason.kind:
        case MountpointErrorKind.NOT_MOUNTED:
            return "it is not mounted"
        case MountpointErrorKind.PROBE_FAILED:
            failure = (
                f"{reason.command} failed (exit {reason.exit_code}):"
                f" {reason.stderr or ''}"
            ).rstrip()
            return f"its mount state could not be read: {failure}"
        case MountpointErrorKind.TOOL_NOT_INSTALLED:
            return f"{reason.command or 'a probe tool'} is not installed"
        case MountpointErrorKind.UNREACHABLE:
            return f"its host could not be reached: {reason.error}"


def format_unsupported_engine(error: UnsupportedEngineError) -> str:
    """Return the error for a sync whose engine is not rsync."""
    return (
        f"Error: sync '{error.sync_slug}' has type '{error.sync_type}', which generated"
        " scripts do not support yet. Run it with 'nbkp run', or set 'enabled: false'"
        " on it in a copy of the configuration file to generate a script without it."
    )


def format_volume_without_path(
    error: VolumeWithoutPathError,
    mountpoints: DiscoveredMountpoints,
) -> str:
    """Return the error for a volume that has no path and no mountpoint found."""
    unresolved = mountpoints.unresolved.get(error.volume_slug)
    reason = (
        format_unresolved_mountpoint(unresolved)
        if unresolved is not None
        else "it was not probed"
    )
    return (
        f"Error: volume '{error.volume_slug}' has no 'path', and its mountpoint"
        f" could not be found because {reason}. Generated scripts do not manage"
        " mounts, so they need each volume's mountpoint when they are generated:"
        " mount it with 'nbkp disks mount' and generate the script again. For a"
        " mountpoint that never changes, add an fstab entry that mounts the drive"
        " at a fixed path and set 'path' to it; setting 'path' alone does not"
        " move the mountpoint udisks picks. See 'Mount-point models' in the usage"
        " guide."
    )


def format_discovered_mountpoint(slug: VolumeSlug, path: str) -> str:
    """Return the note that a volume without a path uses its current mountpoint."""
    return (
        f"Volume '{slug}' has no 'path': using its current mountpoint {path}."
        " Generate the script again if the drive is mounted elsewhere."
    )


def format_syncs_left_out(syncs: Collection[SyncSlug]) -> str:
    """Return the warning that the script never runs *syncs*."""
    return (
        f"Warning: the script leaves out {', '.join(syncs)}, and fails because of it:"
        f" {LOCK_FILE} has no id for a drive or a folder that it uses, or has other"
        " sources for its destination. Run 'nbkp lock' with the drives connected, then"
        " generate the script again."
    )


def format_write_failed(path: Path, error: OSError) -> str:
    """Return the error for a script that could not be written to *path*."""
    return (
        f"Error: cannot write {path}: {error.strerror or error}. Make its"
        " directory writable, or pick another --output-file."
    )


def format_written(path: Path) -> str:
    """Return the note that the script was written to *path*."""
    return f"Written to {path}"
