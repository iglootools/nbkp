"""
Drive detection and state queries for mount management.

The device-level counterpart of :mod:`nbkp.remote.probes`, which reads files,
directories and symlinks on a volume: these find a block device, its unlocked
mapper and its mountpoint.
"""

import json
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field

from nbkp.config import (
    EncryptionConfig,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    Volume,
)
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.udisks.device import (
    CleartextDevice,
    InnerPartition,
    LogicalVolumeDevice,
    LoopDevice,
    MountableDevice,
    PartitionDevice,
    UuidDevice,
    VolumeDevice,
)
from nbkp.mountengine.udisks.image import (
    ImageState,
    ImageStateKind,
    read_image_state,
)
from nbkp.mountengine.udisks.left_over import LeftOver, OwnershipSigns
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints

# Long enough for udev to finish a lock/unlock or a drive being plugged in; settle
# returns as soon as the queue is empty, so this only bounds the worst case.
_UDEV_SETTLE_TIMEOUT_S = 10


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


def container_device(
    mount: UdisksMountConfig,
    loops: tuple[LoopDevice, ...] = (),
) -> VolumeDevice | None:
    """
    Return the device that holds the volume, plugged in or not.

    An image that is a VeraCrypt volume is only found by the device it is attached to:
    the first of *loops*, or ``None`` without any.
    """
    match mount:
        case UdisksMountConfig(device_uuid=str() as uuid):
            return UuidDevice(uuid)
        case UdisksMountConfig(partition_uuid=str() as uuid):
            return PartitionDevice(uuid)
        case _:
            return next(iter(loops), None)


def find_container(
    volume: Volume,
    mount: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> VolumeDevice | None:
    """
    Return the device that holds the volume, reading its image's.

    ``None`` when the image is not attached: a device with its UUID is then another's.
    """
    if mount.image is None:
        return container_device(mount)
    state = read_image_state(
        volume,
        mount.image,
        container_device(mount),
        resolved_endpoints,
        run=run,
    )
    return (
        container_device(mount, state.loops)
        if state.kind is ImageStateKind.ATTACHED
        else None
    )


def find_left_over(
    volume: Volume,
    mount: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> LeftOver | None:
    """
    Return what a drive that was pulled out left of the disk image, if anything.

    Raises :class:`DeviceProbeError` when the host cannot tell.
    """
    if mount.image is None:
        return None
    state = read_image_state(
        volume,
        mount.image,
        container_device(mount),
        resolved_endpoints,
        signs=OwnershipSigns.of(volume, mount),
        run=run,
    )
    certain = [LeftOver(loop.path, is_certain=True) for loop in state.left_over]
    likely = [
        LeftOver(
            loop.device.path,
            is_certain=False,
            closing_commands=loop.closing_commands,
        )
        for loop in state.unclaimed
    ]
    return next(iter([*certain, *likely]), None)


def detect_device_present(
    volume: Volume,
    device: VolumeDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> bool:
    """
    Check if *device* exists.

    Uses ``test -e`` (not ``-f``) because udev's links are symlinks.
    Maintained by udev — no root, no parsing, works on all
    systemd-based Linux.
    """
    result = run(
        ["test", "-e", device.path],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    return result.returncode == 0


def discover_cleartext_device(
    volume: Volume,
    device: VolumeDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    cascade: bool = False,
    run: VolumeCommandRunner = run_on_volume,
) -> CleartextDevice | None:
    """
    Discover the unlocked cleartext device of the encrypted *device*.

    Runs ``lsblk -rno NAME,TYPE <device>`` and returns
    ``/dev/mapper/<name>`` for the ``crypt`` child, or ``None`` when the
    container is still locked (no crypt child) or the device is absent.
    Raises :class:`DeviceProbeError` when ``lsblk`` itself fails.

    Discovering the device (rather than assuming ``luks-<uuid>``) makes nbkp
    agnostic to what named the mapper: a LUKS2 header label and an
    ``/etc/crypttab`` entry both override the default.

    With *cascade*, as VeraCrypt volumes can be, each cipher has a device on top of
    the one before, and the last is the volume's.
    """
    rows = _lsblk_rows(
        ["-rno", "NAME,TYPE"],
        volume,
        device,
        resolved_endpoints,
        run=run,
    )
    names = [row[0] for row in rows if row[1:2] == ["crypt"]]
    return (
        CleartextDevice(f"/dev/mapper/{names[-1 if cascade else 0]}") if names else None
    )


def _lsblk_rows(
    options: list[str],
    volume: Volume,
    device: VolumeDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> list[list[str]]:
    """
    Return what ``lsblk`` prints of *device* and all in it, split in three at most.

    Nothing when the device is absent. Raises :class:`DeviceProbeError` when ``lsblk``
    itself fails.
    """
    result = run(
        ["lsblk", *options, device.path],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    match result.returncode:
        case 0:
            return [line.split(maxsplit=2) for line in result.stdout.splitlines()]
        case 32:
            # lsblk: none of the requested devices exists — the container is
            # not plugged in.  Any other non-zero exit means the probe itself
            # failed (lsblk missing, permission problem, …).
            return []
        case _:
            raise DeviceProbeError(
                command="lsblk",
                returncode=result.returncode,
                stderr=result.stderr.strip(),
            )


@dataclass(frozen=True)
class LvmContainer:
    """The state of a device that holds LVM, encrypted or not."""

    unlocked: bool
    """``False`` also when it is not encrypted."""
    logical_volumes: tuple[LogicalVolumeDevice, ...] = ()
    """The active ones, each after those it is made of."""
    mountpoints: Mapping[str, str] = field(default_factory=dict[str, str])
    """Where the devices in it are mounted, by their name in ``/dev/mapper``."""

    def in_use_besides(self, logical_volume: LogicalVolumeDevice) -> bool:
        """Return whether something else in it is mounted, or used as swap."""
        return any(name != logical_volume.mapper_name for name in self.mountpoints)


def read_lvm_container(
    volume: Volume,
    device: VolumeDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> LvmContainer:
    """
    Return the state of *device* and of the LVM in it.

    Raises :class:`DeviceProbeError` as :func:`discover_cleartext_device` does.
    """
    rows = _lsblk_rows(
        ["-lno", "NAME,TYPE,MOUNTPOINT"],
        volume,
        device,
        resolved_endpoints,
        run=run,
    )
    found = (
        LogicalVolumeDevice.from_mapper_name(row[0])
        for row in rows
        if row[1:2] == ["lvm"]
    )
    return LvmContainer(
        unlocked=any(row[1:2] == ["crypt"] for row in rows),
        # A thin volume is listed under each part of its pool.
        logical_volumes=tuple(dict.fromkeys(lv for lv in found if lv is not None)),
        mountpoints={row[0]: row[2].strip() for row in rows if len(row) > 2},  # noqa: PLR2004 -- NAME, TYPE and MOUNTPOINT
    )


def find_cleartext_device(
    volume: Volume,
    encryption: EncryptionConfig,
    device: VolumeDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> CleartextDevice | None:
    """
    Return the cleartext device of *device*, as its *encryption* lays it out.

    ``None`` while it is locked. Raises :class:`DeviceProbeError` as
    :func:`discover_cleartext_device` does.
    """
    return discover_cleartext_device(
        volume,
        device,
        resolved_endpoints,
        cascade=isinstance(encryption, VeraCryptEncryptionConfig),
        run=run,
    )


def device_to_mount(
    volume: Volume,
    mount_config: UdisksMountConfig,
    device: VolumeDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> MountableDevice | None:
    """
    Return *device* itself, or what unlocking it gives when it is encrypted.

    ``None`` while it is locked, or its logical volume not active. Raises
    :class:`DeviceProbeError` as :func:`discover_cleartext_device` does.
    """
    logical_volume = LogicalVolumeDevice.of(mount_config)
    partition = InnerPartition.of(mount_config)
    match mount_config.encryption:
        case _ if logical_volume is not None:
            container = read_lvm_container(volume, device, resolved_endpoints, run=run)
            return (
                logical_volume if logical_volume in container.logical_volumes else None
            )
        case None:
            return device
        case encryption:
            cleartext = find_cleartext_device(
                volume,
                encryption,
                device,
                resolved_endpoints,
                run=run,
            )
            if cleartext is None or partition is None:
                return cleartext
            held = read_partitions(
                volume,
                cleartext,
                partition,
                resolved_endpoints,
                run=run,
            )
            return partition if held.kind is ImageStateKind.ATTACHED else None


def read_partitions(
    volume: Volume,
    device: CleartextDevice,
    partition: InnerPartition,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> ImageState:
    """
    Return whether the partitions of *device* have devices, *partition* among them.

    They do once a loop device is attached to it, as to a disk image. Raises
    :class:`DeviceProbeError` as :func:`read_image_state` does.
    """
    return read_image_state(
        volume,
        device.path,
        partition.device,
        resolved_endpoints,
        run=run,
    )


def resolve_target_device(
    volume: Volume,
    mount_config: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> MountableDevice | None:
    """
    Resolve the block device to mount/unmount for a volume.

    For unencrypted volumes this is ``/dev/disk/by-uuid/<fs-uuid>``.  For
    encrypted volumes it is the discovered cleartext mapper, or ``None`` when
    the container is still locked or absent, its logical volume not active, or its
    image not attached.  Raises
    :class:`DeviceProbeError` when the state cannot be determined.
    """
    device = find_container(volume, mount_config, resolved_endpoints, run=run)
    return (
        device_to_mount(volume, mount_config, device, resolved_endpoints, run=run)
        if device is not None
        else None
    )


@dataclass(frozen=True)
class ActiveMount:
    """Where a filesystem is mounted, and the device udisks unmounts it by."""

    device: str
    """Its path, as the kernel names it."""
    mountpoint: str


def find_mount(
    volume: Volume,
    device: MountableDevice,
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
        ["findmnt", "--source", device.path, "-n", "--nofsroot", "-o", "SOURCE,TARGET"],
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
    elif isinstance(device, UuidDevice):
        return _find_btrfs_mount(volume, device.uuid, resolved_endpoints, run=run)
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
    device: MountableDevice,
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
    mount_config: UdisksMountConfig,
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
