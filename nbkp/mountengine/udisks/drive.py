"""
Comparing a drive with what the config says of it, without changing anything.

Everything is read as the backup user: ``lsblk`` shows what udev knows of each device,
which takes no privilege. What it cannot show, such as the filesystem of a locked
drive, is reported as not checked, never as right.
"""

import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from nbkp.config import (
    DriveConfig,
    LuksEncryptionConfig,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    Volume,
    is_full_uuid,
    is_partition_uuid,
)
from nbkp.mountengine.comparison import (
    BlockDevice,
    CheckOutcome,
    DriveField,
    FieldCheck,
    NotCheckedReason,
    same,
)
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.udisks.detection import settle_udev
from nbkp.mountengine.udisks.device import LogicalVolumeDevice
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints

LUKS = "crypto_LUKS"
"""What ``lsblk`` calls a LUKS container, in the place of a filesystem."""

_BY_ID = "disk/by-id/"

# sysfs rather than losetup, which Debian keeps out of a normal user's PATH.
_LOOPS_OF_IMAGE = """\
image=$(readlink -m "$1")
for file in /sys/block/loop*/loop/backing_file; do
    [ "$(cat "$file" 2>/dev/null)" = "$image" ] || continue
    device=${file#/sys/block/}
    echo "/dev/${device%%/*}"
done
"""

# Without NAME, lsblk prints a flat list: which device holds which is lost.
_COLUMNS = "NAME,PATH,TYPE,SIZE,FSTYPE,UUID,LABEL,PARTLABEL,PARTUUID"


MIB = 1024 * 1024

SIZE_TOLERANCE = 4 * MIB
"""How far a size can be from the one in the config: LVM rounds up to this."""

UNFINISHED = "nbkp-unfinished"
"""The name of a partition until the script of ``disks create-script`` is done."""


@dataclass(frozen=True)
class FoundDrives:
    """What :func:`find_drive` found."""

    attached: bool
    """Whether the disk that the config names is there, or a drive that fits."""
    devices: tuple[BlockDevice, ...] = ()
    """The ones that could be the volume. One, unless the config fits several."""
    contents: tuple[BlockDevice, ...] = ()
    """What the disk holds, which can be something else."""


@dataclass(frozen=True)
class DiskState:
    """What there is where a drive is to be."""

    exists: bool
    """Whether the drive is there, on this disk or on another."""
    attached: bool
    """Whether the disk is."""
    contents: tuple[BlockDevice, ...] = ()
    """What the disk holds that is recognized. It can hold more."""
    unfinished: bool = False
    """Whether creating the drive was stopped halfway. It then has its UUID already."""


type Lineage = tuple[BlockDevice, ...]
"""A device, after those that hold it: the disk is first."""


@dataclass(frozen=True)
class AttachedDisk:
    """A disk that is plugged into a host, with what it holds."""

    links: tuple[str, ...]
    """Its lasting names, the one to prefer first."""
    devices: tuple[Lineage, ...]
    """The disk itself, then all that is on it."""

    @property
    def device(self) -> BlockDevice:
        """Return the disk itself."""
        return self.devices[0][0]

    @property
    def contents(self) -> tuple[BlockDevice, ...]:
        """Return what it holds that is recognized, and its partitions."""
        return _contents(d[-1] for d in self.devices)

    @property
    def volumes(self) -> tuple[BlockDevice, ...]:
        """Return the encrypted volumes, and the filesystems outside of them."""
        return tuple(
            d[-1]
            for d in self.devices
            if d[-1].filesystem is not None
            and (d[-1].filesystem == LUKS or _is_plain(d))
            and not _is_efi(d[-1])
        )

    @property
    def holds_system(self) -> bool:
        """Return whether the host runs from it."""
        return any(
            d[-1].mountpoint is not None
            and (d[-1].mountpoint == "/" or d[-1].mountpoint.startswith("/boot"))
            for d in self.devices
        )


@dataclass(frozen=True)
class DriveDescription:
    """What a drive says of itself, as the config has it."""

    drive: DriveConfig
    is_locked: bool = False
    """Whether its filesystem does not show, as the volume is locked."""


type _ProbeFn = Callable[..., str]
"""Runs a command that only reads, and returns what it prints."""


def check_drive(
    volume: Volume,
    mount: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> tuple[FieldCheck, ...] | None:
    """
    Compare the drive of *volume* with its config, or return ``None`` when it is absent.

    So is a disk image that is not attached. Raises :class:`DeviceProbeError` when a
    probe fails.
    """
    drive = mount.drive or DriveConfig()
    devices, disk, probe = _read_drives(volume, drive, resolved_endpoints, run)
    if mount.image is not None:
        return _check_image(mount, mount.image, devices, probe)
    holders = [d for d in devices if _is_holder(d[-1], mount)]
    if holders:
        return tuple(_compare(mount, devices, holders, disk, probe))
    on_disk = [d[-1] for d in devices if any(held.path == disk for held in d)]
    if not on_disk:
        return None
    return (
        FieldCheck(
            *_uuid_of(mount),
            contents=_contents(on_disk),
        ),
    )


def _check_image(
    mount: UdisksMountConfig,
    image: str,
    devices: list[Lineage],
    probe: _ProbeFn,
) -> tuple[FieldCheck, ...] | None:
    loops = probe("sh", "-c", _LOOPS_OF_IMAGE, "sh", image).split()
    if not loops:
        return None
    attached = same(DriveField.IMAGE, image, image)
    in_image = [d for d in devices if d[0].path in loops]
    named = mount.device_uuid is not None or mount.partition_uuid is not None
    holders = [
        d for d in in_image if (_is_holder(d[-1], mount) if named else len(d) == 1)
    ]
    if not holders:
        contents = _contents(d[-1] for d in in_image)
        return (attached, FieldCheck(*_uuid_of(mount), contents=contents))
    # Of a copy of the image, or of the drive that it is a copy of.
    others = [d for d in devices if d[0].path not in loops and _is_holder(d[-1], mount)]
    return (
        attached,
        *_compare(mount, devices, [holders[0], *others], None, probe),
    )


def find_drive(
    volume: Volume,
    mount: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> FoundDrives:
    """
    Look for the drive of *volume* by what the config says of it, without its UUID.

    By its disk when that is attached, and by its labels otherwise, or when the disk
    holds several that fit. Raises :class:`DeviceProbeError` when a probe fails.
    """
    drive = mount.drive or DriveConfig()
    devices, disk, _ = _read_drives(volume, drive, resolved_endpoints, run)
    on_disk = [d for d in devices if disk is not None and d[0].path == disk]
    fitting = [d for d in on_disk or devices if _could_hold(d, mount)]
    labelled = [d for d in fitting if _has_labels(d, drive)]
    found = (
        fitting
        if on_disk and len(fitting) == 1
        else labelled or (fitting if on_disk else [])
    )
    return FoundDrives(
        attached=bool(on_disk or found),
        # The devices of one filesystem, such as a btrfs one, count once.
        devices=tuple({d[-1].uuid: d[-1] for d in found}.values()),
        contents=_contents(d[-1] for d in on_disk),
    )


def read_disk(
    volume: Volume,
    mount: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> DiskState:
    """
    Return whether the drive of *volume* exists, and what its disk holds otherwise.

    Raises :class:`DeviceProbeError` when a probe fails.
    """
    drive = mount.drive or DriveConfig()
    devices, disk, _ = _read_drives(volume, drive, resolved_endpoints, run)
    on_disk = [d for d in devices if disk is not None and d[0].path == disk]
    return DiskState(
        exists=any(_is_holder(d[-1], mount) for d in devices),
        attached=bool(on_disk),
        contents=_contents(d[-1] for d in on_disk),
        unfinished=any(d[-1].partition_label == UNFINISHED for d in on_disk),
    )


def list_disks(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> list[AttachedDisk]:
    """
    Return the disks of the host of *volume*.

    Raises :class:`DeviceProbeError` when a probe fails.
    """
    probe = _probe_of(volume, resolved_endpoints, run)
    devices = _read_devices(
        probe("lsblk", "--json", "--bytes", "--output", f"{_COLUMNS},MODEL,MOUNTPOINT"),
    )
    disks = [d[0] for d in devices if len(d) == 1 and d[0].type == "disk"]
    return [
        AttachedDisk(
            _links_of(disk.path, probe),
            tuple(d for d in devices if d[0].path == disk.path),
        )
        for disk in disks
        # Compressed memory is a disk without a size, or used as swap.
        if disk.size != 0 and not disk.name.startswith("zram")
    ]


def describe_drive(
    volume: Volume,
    mount: UdisksMountConfig,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> DriveDescription | None:
    """
    Return all that `drive` can say of the drive of *volume*, ``None`` when it is away.

    Raises :class:`DeviceProbeError` when a probe fails.
    """
    probe = _probe_of(volume, resolved_endpoints, run)
    devices = _read_devices(probe("lsblk", "--json", "--bytes", "--output", _COLUMNS))
    lineage = next((d for d in devices if _is_holder(d[-1], mount)), None)
    return (
        describe(mount, lineage, devices, _links_of(lineage[0].path, probe))
        if lineage is not None
        else None
    )


def describe(
    mount: UdisksMountConfig,
    lineage: Lineage,
    devices: Sequence[Lineage],
    links: Sequence[str],
) -> DriveDescription:
    """Return what `drive` can say of the volume that the end of *lineage* holds."""
    holder = lineage[-1]
    mounted = _find_filesystem(mount, holder, devices)
    inside = mounted if isinstance(mounted, BlockDevice) else None
    return DriveDescription(
        DriveConfig(
            disk=next(iter(links), None),
            partition_label=_partition_label(lineage),
            encryption_label=(holder.label or None)
            if _is_luks(mount, holder)
            else None,
            filesystem=inside.filesystem if inside is not None else None,
            filesystem_label=(inside.label or None) if inside is not None else None,
        ),
        is_locked=mounted is NotCheckedReason.LOCKED,
    )


def identify(device: BlockDevice, *, encrypted: bool) -> tuple[str, str | None]:
    """Return the config key to find *device* by, and its value if it has one."""
    if device.uuid is not None and is_full_uuid(device.uuid):
        return "device-uuid", device.uuid
    # exFAT and FAT only have a short id.
    usable = not encrypted and is_partition_uuid(device.partition_uuid or "")
    return "partition-uuid", device.partition_uuid if usable else None


def holds_volume(device: BlockDevice, mount: UdisksMountConfig) -> bool:
    """Return whether *device* has the UUID that *mount* is found by."""
    return _is_holder(device, mount)


def _is_luks(mount: UdisksMountConfig, holder: BlockDevice) -> bool:
    return holder.filesystem == LUKS and isinstance(
        mount.encryption,
        LuksEncryptionConfig,
    )


def _partition_label(lineage: Lineage) -> str | None:
    label = next((d.partition_label for d in lineage if d.type == "part"), None)
    return label if label != UNFINISHED else None


# By what each is the name of: the enclosure, then the drive, then what an enclosure
# often makes up, so that two of them can have the same one.
_LINK_ORDER = ("usb-", "nvme-", "ata-", "mmc-", "scsi-", "wwn-", "nvme-eui.")


def _links_of(path: str, probe: _ProbeFn) -> tuple[str, ...]:
    """Return the lasting names of a disk, the one to prefer first."""
    links = probe("udevadm", "info", "--query=symlink", f"--name={path}").split()

    def rank(name: str) -> int:
        ranks = [i for i, p in enumerate(_LINK_ORDER) if name.startswith(p)]
        return max(ranks, default=len(_LINK_ORDER))

    names = [link.removeprefix(_BY_ID) for link in links if link.startswith(_BY_ID)]
    return tuple(
        f"/dev/{_BY_ID}{name}" for name in sorted(names, key=lambda n: (rank(n), n))
    )


def _is_efi(device: BlockDevice) -> bool:
    """Return whether it is the small partition that macOS adds to every disk."""
    names = (device.label, device.partition_label)
    return device.filesystem == "vfat" and any(
        name is not None and name.upper().startswith("EFI") for name in names
    )


def _is_plain(lineage: Lineage) -> bool:
    """Return whether a filesystem ends *lineage*, with no encryption around it."""
    return lineage[-1].filesystem not in {None, LUKS, "LVM2_member", "swap"} and all(
        held.filesystem != LUKS for held in lineage
    )


def _could_hold(lineage: Lineage, mount: UdisksMountConfig) -> bool:
    """Return whether the last device of *lineage* is of the kind to look for."""
    device = lineage[-1]
    if mount.encryption is not None:
        return device.filesystem == LUKS
    expected = mount.drive.filesystem if mount.drive is not None else None
    # What an encrypted volume holds is not to be found by itself.
    return _is_plain(lineage) and expected in {None, device.filesystem}


def _has_labels(lineage: Lineage, drive: DriveConfig) -> bool:
    """Return whether the drive has each label that shows, and the config gives one."""
    device = lineage[-1]
    partition = next((d.partition_label for d in lineage if d.type == "part"), None)
    pairs = [
        (drive.partition_label, partition),
        (drive.encryption_label, device.label),
        # That of an encrypted volume is inside.
        *(
            [(drive.filesystem_label, device.label)]
            if device.filesystem != LUKS
            else []
        ),
    ]
    given = [(expected, label) for expected, label in pairs if expected is not None]
    return bool(given) and all(expected == label for expected, label in given)


def _contents(devices: Iterable[BlockDevice]) -> tuple[BlockDevice, ...]:
    return tuple(d for d in devices if d.filesystem is not None or d.type == "part")


def _read_drives(
    volume: Volume,
    drive: DriveConfig,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> tuple[list[Lineage], str | None, _ProbeFn]:
    """Return the devices of the host, the disk of *drive*, and what reads more."""
    probe = _probe_of(volume, resolved_endpoints, run)
    devices = _read_devices(probe("lsblk", "--json", "--bytes", "--output", _COLUMNS))
    disk = (
        # -m prints a missing path as it is: no device then has it.
        probe("readlink", "-m", drive.disk).strip() if drive.disk is not None else None
    )
    return devices, disk, probe


def _probe_of(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> _ProbeFn:
    """Return what reads the host of *volume*, once udev is done with its events."""
    settle_udev(volume, resolved_endpoints, run=run)

    def probe(*command: str) -> str:
        result = run([*command], volume, resolved_endpoints, idempotent=True)
        if result.returncode != 0:
            raise DeviceProbeError(command[0], result.returncode, result.stderr.strip())
        return result.stdout

    return probe


def _uuid_of(mount: UdisksMountConfig) -> tuple[DriveField, CheckOutcome, str | None]:
    """Return the start of the check that says that the UUID is not there."""
    return (
        (DriveField.DEVICE_UUID, CheckOutcome.MISMATCH, mount.device_uuid)
        if mount.device_uuid is not None
        else (DriveField.PARTITION_UUID, CheckOutcome.MISMATCH, mount.partition_uuid)
    )


def _read_devices(output: str) -> list[Lineage]:
    def lineages(raw: Mapping[str, Any], above: Lineage) -> Iterator[Lineage]:
        lineage = (*above, _read_device(raw))
        yield lineage
        for child in raw.get("children", []):
            yield from lineages(child, lineage)

    try:
        listed = json.loads(output)["blockdevices"]
    except ValueError as e:
        command = "lsblk"
        raise DeviceProbeError(command, 0, f"its output is not JSON: {e}") from e
    return [d for raw in listed for d in lineages(raw, ())]


def _read_device(raw: Mapping[str, Any]) -> BlockDevice:
    return BlockDevice(
        name=raw["name"],
        path=raw["path"],
        type=raw["type"],
        filesystem=raw["fstype"],
        uuid=raw["uuid"],
        label=raw["label"],
        partition_label=raw["partlabel"],
        partition_uuid=raw["partuuid"],
        size=int(raw["size"]) if raw["size"] is not None else None,
        model=raw.get("model"),
        mountpoint=raw.get("mountpoint"),
    )


def _is_holder(device: BlockDevice, mount: UdisksMountConfig) -> bool:
    return (
        _same_uuid(device.uuid, mount.device_uuid)
        if mount.device_uuid is not None
        # What is opened from a partition has none.
        else _same_uuid(device.partition_uuid, mount.partition_uuid)
    )


def _same_uuid(found: str | None, expected: str | None) -> bool:
    return (
        found is not None and expected is not None and found.lower() == expected.lower()
    )


def _compare(
    mount: UdisksMountConfig,
    devices: list[Lineage],
    holders: list[Lineage],
    disk: str | None,
    probe: _ProbeFn,
) -> Iterator[FieldCheck]:
    drive = mount.drive or DriveConfig()
    lineage = holders[0]
    holder = lineage[-1]
    # A VeraCrypt volume, or LVM, can be all that a disk image holds.
    if mount.device_uuid is not None or mount.partition_uuid is not None:
        yield _check_uuid(mount, holders)
    if drive.disk is not None:
        yield _check_disk(drive.disk, disk, [d[0].path for d in holders], probe)
    if drive.partition_label is not None:
        partition = next((d for d in lineage if d.type == "part"), None)
        yield same(
            DriveField.PARTITION_LABEL,
            drive.partition_label,
            partition.partition_label if partition is not None else None,
        )
    mounted = _find_filesystem(mount, holder, devices)
    if drive.size_mib is not None:
        yield _check_size(drive, _sized(mount, lineage, mounted))
    yield _check_encryption(mount, holder)
    if drive.encryption_label is not None:
        yield same(
            DriveField.ENCRYPTION_LABEL,
            drive.encryption_label,
            holder.label if holder.filesystem == LUKS else None,
        )
    if drive.filesystem is not None:
        yield _check_inside(DriveField.FILESYSTEM, drive.filesystem, mounted)
    if drive.filesystem_label is not None:
        yield _check_inside(
            DriveField.FILESYSTEM_LABEL,
            drive.filesystem_label,
            mounted,
        )


def _check_uuid(mount: UdisksMountConfig, holders: list[Lineage]) -> FieldCheck:
    field, mismatch, expected = _uuid_of(mount)
    # What udev shows on several paths, such as a RAID, is still one device.
    found = {d[-1].path: d[-1] for d in holders}
    if _has_copy(list(found.values())):
        return FieldCheck(field, mismatch, expected, ", ".join(found))
    return FieldCheck(field, CheckOutcome.OK, expected, expected)


def _has_copy(devices: Sequence[BlockDevice]) -> bool:
    """
    Return whether some of *devices*, which share a UUID, are a drive and its clone.

    Which of them a backup would go to is down to chance.
    """
    # The devices of one btrfs filesystem share its UUID, and an LVM snapshot has that
    # of its origin: neither is a clone. Two LUKS containers are, and so are two
    # partitions with one partition UUID, which a copy of the whole disk has too.
    partitions = [d.partition_uuid for d in devices if d.partition_uuid is not None]
    return (
        len(devices) > 1
        if devices[0].filesystem == LUKS
        else len(set(partitions)) < len(partitions)
    )


def _check_disk(
    expected: str,
    disk: str | None,
    found: list[str],
    probe: _ProbeFn,
) -> FieldCheck:
    if disk in found:
        return FieldCheck(DriveField.DISK, CheckOutcome.OK, expected, disk)
    return FieldCheck(
        DriveField.DISK,
        CheckOutcome.MISMATCH,
        expected,
        found[0],
        links=_links_of(found[0], probe),
    )


def _sized(
    mount: UdisksMountConfig,
    lineage: Lineage,
    mounted: BlockDevice | NotCheckedReason,
) -> BlockDevice | NotCheckedReason:
    """Return the device whose size is the volume's own, or why it does not show."""
    return (
        mounted
        if mount.inner_volume is not None
        else next((d for d in lineage if d.type == "part"), lineage[-1])
    )


def _check_size(
    drive: DriveConfig,
    sized: BlockDevice | NotCheckedReason,
) -> FieldCheck:
    if isinstance(sized, NotCheckedReason):
        return FieldCheck(
            DriveField.SIZE,
            CheckOutcome.NOT_CHECKED,
            drive.size,
            reason=sized,
        )
    size, expected = sized.size or 0, (drive.size_mib or 0) * MIB
    same = abs(size - expected) <= SIZE_TOLERANCE
    return FieldCheck(
        DriveField.SIZE,
        CheckOutcome.OK if same else CheckOutcome.MISMATCH,
        drive.size,
        drive.size if same else format_size(size),
    )


def format_size(size: int) -> str:
    """Return *size*, in bytes, as the config can have it."""
    units = {"TiB": 1024 * 1024, "GiB": 1024, "MiB": 1}
    mib = round(size / MIB)
    unit, factor = next(
        ((u, f) for u, f in units.items() if mib > 0 and mib % f == 0),
        ("MiB", 1),
    )
    return f"{mib // factor}{unit}"


def _check_encryption(mount: UdisksMountConfig, holder: BlockDevice) -> FieldCheck:
    found = "luks" if holder.filesystem == LUKS else None
    match mount.encryption:
        case VeraCryptEncryptionConfig() if holder.filesystem is None:
            return FieldCheck(
                DriveField.ENCRYPTION,
                CheckOutcome.NOT_CHECKED,
                "veracrypt",
                reason=NotCheckedReason.NOT_RECOGNIZABLE,
            )
        case VeraCryptEncryptionConfig():
            return FieldCheck(
                DriveField.ENCRYPTION,
                CheckOutcome.MISMATCH,
                "veracrypt",
                found or holder.filesystem,
            )
        case LuksEncryptionConfig():
            return same(DriveField.ENCRYPTION, "luks", found)
        case None:
            outcome = CheckOutcome.OK if found is None else CheckOutcome.MISMATCH
            return FieldCheck(DriveField.ENCRYPTION, outcome, None, found)


def _find_filesystem(
    mount: UdisksMountConfig,
    holder: BlockDevice,
    devices: Sequence[Lineage],
) -> BlockDevice | NotCheckedReason:
    """Return the device with the filesystem to mount, or why it does not show."""
    unlocks = holder.filesystem == LUKS or isinstance(
        mount.encryption,
        VeraCryptEncryptionConfig,
    )
    if not unlocks and mount.inner_volume is None:
        return holder
    inside = [
        d[-1]
        for d in devices
        if d[-1].path != holder.path and any(held.path == holder.path for held in d)
    ]
    if not inside:
        return NotCheckedReason.LOCKED if unlocks else NotCheckedReason.NOT_VISIBLE
    if mount.volume_uuid is not None:
        # They are not among what is inside, but on a loop device made for them.
        inside = [d[-1] for d in devices]
    logical_volume = LogicalVolumeDevice.of(mount)
    found = next(
        (
            d
            for d in inside
            if (
                d.name == logical_volume.mapper_name
                if logical_volume is not None
                else _same_uuid(d.uuid, mount.volume_uuid)
                if mount.volume_uuid is not None
                else d.type == "crypt"
            )
        ),
        None,
    )
    return found if found is not None else NotCheckedReason.NOT_VISIBLE


def _check_inside(
    field: DriveField,
    expected: str,
    mounted: BlockDevice | NotCheckedReason,
) -> FieldCheck:
    match mounted:
        case NotCheckedReason() as reason:
            return FieldCheck(field, CheckOutcome.NOT_CHECKED, expected, reason=reason)
        case BlockDevice():
            found = (
                mounted.filesystem if field is DriveField.FILESYSTEM else mounted.label
            )
            return same(field, expected, found)
