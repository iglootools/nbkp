"""
Drive detection and state queries for mount management.

The device-level counterpart of :mod:`nbkp.remote.probes`, which reads files,
directories and symlinks on a volume: these find a block device, its unlocked
mapper and its mountpoint.
"""

import json
import subprocess
from dataclasses import dataclass

from nbkp.config import MountConfig, Volume
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints


class DeviceProbeError(Exception):
    """
    A read-only device probe failed, so the device state is unknown.

    Raised instead of returning ``None`` so that "the probe failed" is not
    mistaken for "the container is locked" (which would, e.g., make umount
    skip the lock step on a drive that is in fact unlocked).
    """

    def __init__(self, command: str, returncode: int, stderr: str) -> None:
        """Build the error from the failed probe command, its exit status and stderr."""
        super().__init__(f"{command} failed (exit {returncode}): {stderr}".rstrip())
        self.command = command
        self.returncode = returncode
        self.stderr = stderr


# Long enough for udev to finish a lock/unlock or a drive being plugged in; settle
# returns as soon as the queue is empty, so this only bounds the worst case.
_UDEV_SETTLE_TIMEOUT_S = 10


# udev's links from a filesystem or LUKS container's UUID to its device.
_BY_UUID_DIR = "/dev/disk/by-uuid/"


# The shell's exit statuses for a command it could not run: not executable (126)
# or not found (127).
_COMMAND_NOT_RUN = frozenset({126, 127})


def settle_udev(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> None:
    """
    Wait until udev has processed the pending device events.

    A lock, an unlock or a newly plugged drive makes udev remove and re-create the
    ``/dev/disk/by-uuid`` links, so a check right after one can miss a device that
    is there. Settling first closes that window, and costs nothing when the queue
    is already empty, as it is for a drive that is genuinely absent.

    A non-zero exit from ``udevadm settle`` is not an error here. It exits non-zero
    when its timeout expires with events still queued, which a burst of events for
    other devices causes. Settling only narrows a race: the probe that follows reads
    the device state itself and reports what it finds, so a busy queue must not fail
    the mount or the umount.

    A ``udevadm`` that cannot be run is an error, though: settling would be skipped
    every time and the race left open. Raises :class:`DeviceProbeError` when the
    host's shell cannot run it (exit 126 or 127). A local ``FileNotFoundError``
    propagates, as an SSH failure does, for the caller to report the missing tool
    or the unreachable host.
    """
    result = run(
        ["udevadm", "settle", f"--timeout={_UDEV_SETTLE_TIMEOUT_S}"],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    if result.returncode in _COMMAND_NOT_RUN:
        raise DeviceProbeError(
            command="udevadm settle",
            returncode=result.returncode,
            stderr=result.stderr.strip(),
        )


def detect_device_present(
    volume: Volume,
    device_uuid: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """
    Check if a device UUID exists in ``/dev/disk/by-uuid/``.

    Uses ``test -e`` (not ``-f``) because these entries are symlinks.
    Maintained by udev — no root, no parsing, works on all
    systemd-based Linux.
    """
    result = run(
        ["test", "-e", f"/dev/disk/by-uuid/{device_uuid}"],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    return result.returncode == 0


def discover_cleartext_device(
    volume: Volume,
    luks_uuid: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> str | None:
    """
    Discover the unlocked cleartext device for a LUKS container.

    Runs ``lsblk -rno NAME,TYPE /dev/disk/by-uuid/<luks-uuid>`` and returns
    ``/dev/mapper/<name>`` for the ``crypt`` child, or ``None`` when the
    container is still locked (no crypt child) or the device is absent.
    Raises :class:`DeviceProbeError` when ``lsblk`` itself fails.

    Discovering the device (rather than assuming ``luks-<uuid>``) makes nbkp
    agnostic to what named the mapper: a LUKS2 header label and an
    ``/etc/crypttab`` entry both override the default.
    """
    result = run(
        ["lsblk", "-rno", "NAME,TYPE", f"/dev/disk/by-uuid/{luks_uuid}"],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    match result.returncode:
        case 0:
            rows = (line.split() for line in result.stdout.splitlines())
            return next(
                (f"/dev/mapper/{row[0]}" for row in rows if row[1:2] == ["crypt"]),
                None,
            )
        case 32:
            # lsblk: none of the requested devices exists — the container is
            # not plugged in.  Any other non-zero exit means the probe itself
            # failed (lsblk missing, permission problem, …).
            return None
        case _:
            raise DeviceProbeError(
                command="lsblk",
                returncode=result.returncode,
                stderr=result.stderr.strip(),
            )


def resolve_target_device(
    volume: Volume,
    mount_config: MountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> str | None:
    """
    Resolve the block device to mount/unmount for a volume.

    For unencrypted volumes this is ``/dev/disk/by-uuid/<fs-uuid>``.  For
    encrypted volumes it is the discovered cleartext mapper, or ``None`` when
    the container is still locked or absent.  Raises :class:`DeviceProbeError`
    when the state cannot be determined.
    """
    if mount_config.encryption is None:
        return f"/dev/disk/by-uuid/{mount_config.device_uuid}"
    return discover_cleartext_device(
        volume,
        mount_config.device_uuid,
        resolved_endpoints,
        run=run,
    )


@dataclass(frozen=True)
class ActiveMount:
    """Where a filesystem is mounted, and the device udisks unmounts it by."""

    device: str
    mountpoint: str


def find_mount(
    volume: Volume,
    device: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> ActiveMount | None:
    """
    Return the current mount of ``device``, or ``None`` if unmounted.

    Runs ``findmnt --source <device>``.  Authoritative for both fstab-declared
    paths and udisks's ``/run/media`` defaults, and works for the
    already-mounted idempotent case.  Raises :class:`DeviceProbeError`
    when ``findmnt`` itself fails, so that a failed probe is not mistaken for
    "not mounted" (which would make umount skip the unmount).

    The mount's device is the one the kernel reports, never a ``by-uuid`` link:
    udev can point the link at another device of the same btrfs filesystem a
    moment later.
    """
    # findmnt, not udisks' Filesystem.MountPoints.
    # See "Why findmnt for every mount query, not udisks" in docs/internals.md.
    result = run(
        ["findmnt", "--source", device, "-n", "--nofsroot", "-o", "SOURCE,TARGET"],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    stdout = findmnt_stdout(result)
    mounts = stdout.strip().splitlines() if stdout is not None else []
    if mounts:
        # A device path has no space, a mountpoint can.
        source, mountpoint = mounts[0].split(maxsplit=1)
        return ActiveMount(device=source, mountpoint=mountpoint.strip())
    elif device.startswith(_BY_UUID_DIR):
        return _find_btrfs_mount(
            volume,
            device.removeprefix(_BY_UUID_DIR),
            resolved_endpoints,
            run=run,
        )
    else:
        return None


def _find_btrfs_mount(
    volume: Volume,
    fs_uuid: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> ActiveMount | None:
    """
    Return the mount of the btrfs filesystem *fs_uuid*, whichever device it names.

    See "Btrfs across several devices" in docs/internals.md.
    """
    result = run(
        [
            "findmnt",
            "-t",
            "btrfs",
            "--list",
            "--json",
            "--nofsroot",
            "-o",
            "UUID,SOURCE,TARGET",
        ],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    stdout = findmnt_stdout(result)
    mounts = (
        json.loads(stdout)["filesystems"]
        if stdout is not None and stdout.strip()
        else []
    )
    return next(
        (
            ActiveMount(device=mount["source"], mountpoint=mount["target"])
            for mount in mounts
            if (mount["uuid"] or "").lower() == fs_uuid.lower()
        ),
        None,
    )


def find_mountpoint(
    volume: Volume,
    device: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> str | None:
    """
    Return the current mountpoint of ``device``, or ``None`` if unmounted.

    Raises :class:`DeviceProbeError` as :func:`find_mount` does.
    """
    mount = find_mount(volume, device, resolved_endpoints, run=run)
    return mount.mountpoint if mount is not None else None


def findmnt_stdout(result: subprocess.CompletedProcess[str]) -> str | None:
    """
    Return a findmnt query's stdout, or ``None`` when nothing matched.

    findmnt exits 1, silently, when nothing matches; it also exits 1 on errors,
    but those print a message. Any failure raises :class:`DeviceProbeError`, so
    that a failed probe is never mistaken for "no match".
    """
    match result.returncode:
        case 0:
            return result.stdout
        case 1 if not result.stderr.strip():
            return None
        case _:
            raise DeviceProbeError(
                command="findmnt",
                returncode=result.returncode,
                stderr=result.stderr.strip(),
            )


def resolve_effective_path(
    volume: Volume,
    mount_config: MountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> str | None:
    """
    Resolve where a mount-managed volume is (or should be) located.

    When ``volume.path`` is declared it is authoritative (Option A — fstab
    mounts the device there).  When omitted (Option B), the mountpoint udisks
    chose is discovered via ``findmnt``; returns ``None`` if the device is not
    currently mounted (or the LUKS container is still locked).  Raises
    :class:`DeviceProbeError` when the state cannot be determined.
    """
    if volume.path is not None:
        return volume.path
    device = resolve_target_device(volume, mount_config, resolved_endpoints, run=run)
    if device is None:
        return None
    return find_mountpoint(volume, device, resolved_endpoints, run=run)
