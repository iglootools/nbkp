"""
Mount state probing: tool availability, config validation, runtime state.

Probes whether udisks tools are installed and whether volumes are currently
unlocked/mounted.  Used by both ``disks status`` and preflight checks.
"""

import shlex
import shutil
from dataclasses import dataclass, replace
from functools import partial

from nbkp.config import (
    LuksEncryptionConfig,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    Volume,
)
from nbkp.mountengine.capabilities import MountCapabilities, MountToolCapabilities
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.observation import MountObservation
from nbkp.mountengine.results import MountFailureKind
from nbkp.mountengine.udisks.commands import cleartext_mapper_name
from nbkp.mountengine.udisks.detection import (
    container_device,
    detect_device_present,
    find_cleartext_device,
    find_mountpoint,
    findmnt_stdout,
    read_lvm_container,
    read_partitions,
)
from nbkp.mountengine.udisks.device import (
    InnerPartition,
    LogicalVolumeDevice,
    MountableDevice,
    PartitionDevice,
    UnlockedDevice,
    VolumeDevice,
)
from nbkp.mountengine.udisks.image import ImageStateKind, read_image_state
from nbkp.mountengine.udisks.left_over import OwnershipSigns
from nbkp.mountengine.udisks.partitions import PYTHON
from nbkp.remote.dispatch import (
    VolumeCommandRunner,
    WhichFn,
    check_command_available,
    run_on_volume,
)
from nbkp.remote.endpoints import ResolvedEndpoints

# udisks2 btrfs module locations (best-effort across distros).  The module
# (from the ``udisks2-btrfs`` package) is ``libudisks2_btrfs.so`` under
# ``udisks2/modules/`` — distinct from the libblockdev ``libbd_btrfs`` library.
_BTRFS_MODULE_PROBE = (
    "ls /usr/lib/*/udisks2/modules/libudisks2_btrfs.so "
    "/usr/lib/udisks2/modules/libudisks2_btrfs.so "
    "/usr/lib64/udisks2/modules/libudisks2_btrfs.so "
    "/usr/libexec/udisks2/modules/libudisks2_btrfs.so 2>/dev/null | grep -q ."
)

# The one for LVM, in the udisks2-lvm2 package, is in the same directory.
_LVM_MODULE_PROBE = _BTRFS_MODULE_PROBE.replace("_btrfs.so", "_lvm2.so")

# udisksd leaves TrueCrypt and VeraCrypt volumes alone unless this file exists when it
# starts. Its content does not matter.
TCRYPT_CONF = "/etc/udisks2/tcrypt.conf"
"""What makes udisks unlock VeraCrypt volumes."""


def probe_mount_tools(
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
    which: WhichFn = shutil.which,
) -> MountToolCapabilities:
    """
    Probe mount management tool availability on the host.

    Probes all tools that might be needed by any volume on this host.
    Which tools are actually *required* is determined during error
    interpretation (``SshEndpointToolNeeds``).
    """
    available = partial(
        check_command_available,
        volume,
        resolved_endpoints=resolved_endpoints,
        run=run,
        which=which,
    )
    has_udisksctl = available("udisksctl")
    has_findmnt = available("findmnt")
    has_lsblk = available("lsblk")
    has_udevadm = available("udevadm")
    has_stdio_bridge = available("systemd-stdio-bridge")
    has_python = available(PYTHON)
    tcrypt_enabled = (
        run(
            ["test", "-e", TCRYPT_CONF],
            volume,
            resolved_endpoints,
            idempotent=True,
        ).returncode
        == 0
    )
    udisksd_running = (
        run(
            ["udisksctl", "status"],
            volume,
            resolved_endpoints,
            idempotent=True,
        ).returncode
        == 0
        if has_udisksctl
        else False
    )
    has_btrfs_module, has_lvm_module = (
        run(
            ["sh", "-c", probe],
            volume,
            resolved_endpoints,
            idempotent=True,
        ).returncode
        == 0
        for probe in (_BTRFS_MODULE_PROBE, _LVM_MODULE_PROBE)
    )
    return MountToolCapabilities(
        has_udisksctl=has_udisksctl,
        udisksd_running=udisksd_running,
        has_btrfs_module=has_btrfs_module,
        has_lvm_module=has_lvm_module,
        has_findmnt=has_findmnt,
        has_lsblk=has_lsblk,
        has_udevadm=has_udevadm,
        has_stdio_bridge=has_stdio_bridge,
        has_python=has_python,
        tcrypt_enabled=tcrypt_enabled,
    )


@dataclass(frozen=True)
class FstabEntry:
    """The ``/etc/fstab`` line whose mountpoint is the volume's declared path."""

    source: str
    """Device spec as written (``UUID=…``, ``/dev/mapper/…``, ``LABEL=…``)."""
    target: str


def _check_fstab_entry(
    volume: Volume,
    path: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> FstabEntry | None:
    """
    Return the fstab entry whose TARGET is *path*, or None when there is none.

    Confirms udisks will mount the device at the declared *path* (rather than
    at ``/run/media/...``).  Only meaningful when ``volume.path`` is declared.
    Raises :class:`DeviceProbeError` when ``findmnt`` itself fails (an
    unreadable fstab, for one), so that a failed probe is not mistaken for a
    missing entry.
    """
    # findmnt --fstab, not udisks' Block.Configuration.
    # See "Why findmnt for every mount query, not udisks" in docs/internals.md.
    result = run(
        ["findmnt", "--fstab", "--target", path, "-n", "-P", "-o", "SOURCE,TARGET"],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    stdout = findmnt_stdout(result)
    return (
        _parse_fstab_pairs(stdout.splitlines()[0])
        if stdout is not None and stdout.strip()
        else None
    )


def _parse_fstab_pairs(line: str) -> FstabEntry | None:
    """Parse one ``findmnt -P`` line (``SOURCE="…" TARGET="…"``)."""
    pairs = dict(field.split("=", 1) for field in shlex.split(line) if "=" in field)
    return (
        FstabEntry(source=pairs["SOURCE"], target=pairs["TARGET"])
        if "SOURCE" in pairs and "TARGET" in pairs
        else None
    )


def fstab_source_matches(
    source: str,
    mount: UdisksMountConfig,
    cleartext_device: str | None,
) -> bool:
    """
    Whether an fstab SOURCE plausibly designates this volume's device.

    Only *contradictions* are rejected — a spec that names a different device
    in a form we can check.  Forms nbkp cannot resolve without extra probes
    (``LABEL=``, ``PARTUUID=``, ``/dev/sdX``, and for encrypted volumes the
    inner filesystem's ``UUID=``, which the config does not record) are given
    the benefit of the doubt: rejecting them would flag valid setups.

    - Unencrypted: ``UUID=<x>`` / ``/dev/disk/by-uuid/<x>`` must name
      ``device-uuid``. With a ``partition-uuid`` instead, that UUID is not known, and
      ``PARTUUID=<x>`` / ``/dev/disk/by-partuuid/<x>`` must name the partition.
    - Encrypted: the entry must not name the LUKS container itself (it
      cannot be mounted), and a ``/dev/mapper/<name>`` must be the cleartext
      device — the discovered one when unlocked, else udisks's default name.
      A cleartext device known only by its kernel name (``/dev/dm-N``, what
      udisks reports right after unlocking it) cannot be told apart from a
      mapper name without a probe, so any mapper name is accepted then.
    - A logical volume: the same, except that its mapper name is always known.
      In a disk image without encryption, no UUID is known.
    - A partition inside an encrypted volume: the UUID is that of its filesystem,
      which is known, and it has no mapper name.
    - VeraCrypt: the same, except that the default name cannot be known: udisks
      makes it from the device's number, which changes.
    """
    uuid = mount.device_uuid.lower() if mount.device_uuid is not None else None
    spec = source.strip()
    lowered = spec.lower()
    names_uuid = lowered.removeprefix("uuid=").removeprefix("/dev/disk/by-uuid/")
    is_uuid_spec = names_uuid != lowered
    logical_volume = LogicalVolumeDevice.of(mount)
    known = logical_volume.path if logical_volume is not None else cleartext_device
    match mount.encryption:
        case _ if mount.volume_uuid is not None:
            return not spec.startswith("/dev/mapper/") and (
                not is_uuid_spec or names_uuid == mount.volume_uuid.lower()
            )
        case None if logical_volume is not None:
            return not spec.startswith("/dev/mapper/") or spec == logical_volume.path
        case None if mount.partition_uuid is not None:
            return not lowered.startswith(
                ("partuuid=", "/dev/disk/by-partuuid/"),
            ) or _names_partition(lowered, mount.partition_uuid)
        case None:
            return not is_uuid_spec or names_uuid == uuid
        case LuksEncryptionConfig():
            return not (is_uuid_spec and names_uuid == uuid) and (
                not spec.startswith("/dev/mapper/")
                or _matches_cleartext_mapper(spec, uuid, known)
            )
        case VeraCryptEncryptionConfig():
            return not _names_partition(lowered, mount.partition_uuid) and (
                not spec.startswith("/dev/mapper/")
                or _matches_cleartext_mapper(spec, None, known)
            )


def _names_partition(spec: str, partition_uuid: str | None) -> bool:
    return partition_uuid is not None and spec in {
        f"partuuid={partition_uuid.lower()}",
        PartitionDevice(partition_uuid).path,
    }


def _matches_cleartext_mapper(
    spec: str,
    uuid: str | None,
    cleartext_device: str | None,
) -> bool:
    match cleartext_device:
        case None:
            return uuid is None or spec == f"/dev/mapper/{cleartext_mapper_name(uuid)}"
        case device if device.startswith("/dev/mapper/"):
            return spec == device
        case _:
            return True


@dataclass(frozen=True)
class _RuntimeState:
    device_present: bool | None
    unlocked: bool | None
    mounted: bool | None
    cleartext_device: str | None
    effective_path: str | None
    attached: bool | None = None
    image_mountpoints: tuple[str, ...] = ()
    container_mountpoints: tuple[str, ...] = ()
    failure_reason: MountFailureKind | None = None
    """Why mounting would fail, when the state says so already."""


def _probe_image_state(
    volume: Volume,
    mount: UdisksMountConfig,
    image: str,
    mount_tools: MountToolCapabilities | None,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> _RuntimeState:
    """Probe the state of a volume in a disk image, attached or not."""
    try:
        state = read_image_state(
            volume,
            image,
            container_device(mount),
            resolved_endpoints,
            signs=OwnershipSigns.of(volume, mount),
            run=run,
        )
    except DeviceProbeError:
        return _RuntimeState(None, None, None, None, None)
    if state.kind is ImageStateKind.UNREADABLE:
        unknown = _RuntimeState(None, None, None, None, None)
        return replace(unknown, failure_reason=MountFailureKind.IMAGE_UNREADABLE)
    unusable = {
        ImageStateKind.LEFT_OPEN: MountFailureKind.IMAGE_LEFT_OPEN,
        ImageStateKind.MISMATCHED: MountFailureKind.IMAGE_MISMATCH,
    }.get(state.kind)
    if state.is_open:
        found = _probe_runtime_state(
            volume,
            mount,
            container_device(mount, state.open_loops),
            mount_tools,
            resolved_endpoints,
            run=run,
        )
        return replace(
            found,
            # What is attached can be all that is left of a drive that was pulled out.
            device_present=found.device_present
            if state.kind is ImageStateKind.ATTACHED
            else state.exists,
            attached=True,
            image_mountpoints=state.mountpoints,
            failure_reason=unusable or found.failure_reason,
        )
    else:
        return _RuntimeState(
            device_present=state.kind is not ImageStateKind.MISSING,
            unlocked=False if mount.encryption is not None else None,
            mounted=False,
            cleartext_device=None,
            effective_path=None,
            attached=bool(state.loops),
            image_mountpoints=state.mountpoints,
            failure_reason=unusable,
        )


def _probe_runtime_state(
    volume: Volume,
    mount: UdisksMountConfig,
    device: VolumeDevice | None,
    mount_tools: MountToolCapabilities | None,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> _RuntimeState:
    """
    Probe whether *device* is present, unlocked and mounted.

    A tool reported missing by *mount_tools* is not invoked — the matching
    field stays ``None`` (unknown) and the SSH-endpoint layer reports the
    missing tool.  ``mount_tools=None`` means "not probed": try anyway.
    """
    encrypted = mount.encryption is not None
    # What is mounted is not the device itself, but found in it.
    opened = encrypted or mount.logical_volume is not None
    can_lsblk = mount_tools is None or mount_tools.has_lsblk is not False
    can_findmnt = mount_tools is None or mount_tools.has_findmnt is not False
    device_present = device is not None and detect_device_present(
        volume,
        device,
        resolved_endpoints,
        run=run,
    )
    unlocked = (
        _probe_unlocked(volume, mount, device, resolved_endpoints, run=run)
        if opened and device is not None and device_present and can_lsblk
        else _Unlocked(None if device_present else False)
    )
    target_device = unlocked.device if opened else device
    effective_path, mountpoint_known = (
        _probe_mountpoint(volume, target_device, resolved_endpoints, run=run)
        if target_device is not None and device_present and can_findmnt
        else (None, True)
    )
    unlock_known = not opened or unlocked.unlocked is not None
    mount_known = can_findmnt and unlock_known and mountpoint_known
    return _RuntimeState(
        device_present=device_present,
        unlocked=unlocked.unlocked if encrypted else None,
        mounted=(effective_path is not None) if mount_known else None,
        cleartext_device=(
            unlocked.device.path if encrypted and unlocked.device is not None else None
        ),
        effective_path=effective_path,
        container_mountpoints=unlocked.mountpoints,
    )


@dataclass(frozen=True)
class _Unlocked:
    """Whether an encrypted volume is unlocked, and what there is to mount in it."""

    unlocked: bool | None
    """``None`` when it could not be read, ``False`` also for LVM not encrypted."""
    device: UnlockedDevice | None = None
    """What to mount. It can be unlocked with its logical volume inactive."""
    mountpoints: tuple[str, ...] = ()
    """Where all that a container holds is mounted, when it holds several volumes."""


def _probe_unlocked(
    volume: Volume,
    mount: UdisksMountConfig,
    device: VolumeDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> _Unlocked:
    logical_volume = LogicalVolumeDevice.of(mount)
    partition = InnerPartition.of(mount)
    try:
        if logical_volume is None and mount.encryption is not None:
            cleartext = find_cleartext_device(
                volume,
                mount.encryption,
                device,
                resolved_endpoints,
                run=run,
            )
            if cleartext is None or partition is None:
                return _Unlocked(cleartext is not None, cleartext)
            held = read_partitions(
                volume,
                cleartext,
                partition,
                resolved_endpoints,
                run=run,
            )
            return _Unlocked(
                unlocked=True,
                device=partition if held.kind is ImageStateKind.ATTACHED else None,
                mountpoints=held.mountpoints,
            )
        container = read_lvm_container(volume, device, resolved_endpoints, run=run)
    except DeviceProbeError:
        return _Unlocked(None)
    return _Unlocked(
        container.unlocked,
        logical_volume if logical_volume in container.logical_volumes else None,
        tuple(container.mountpoints.values()),
    )


def _probe_mountpoint(
    volume: Volume,
    device: MountableDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> tuple[str | None, bool]:
    """``(mountpoint, known)`` — ``known`` is False when findmnt failed."""
    try:
        return find_mountpoint(volume, device, resolved_endpoints, run=run), True
    except DeviceProbeError:
        return None, False


def _observed_state(obs: MountObservation) -> _RuntimeState:
    return _RuntimeState(
        device_present=obs.device_present,
        unlocked=obs.unlocked,
        mounted=obs.mounted,
        cleartext_device=obs.cleartext_device,
        effective_path=obs.effective_path,
        attached=obs.attached,
        failure_reason=obs.mount_failure_reason,
    )


def check_mount_capabilities(
    volume: Volume,
    mount: UdisksMountConfig,
    mount_tools: MountToolCapabilities | None,
    resolved_endpoints: ResolvedEndpoints,
    mount_observation: MountObservation | None = None,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> MountCapabilities:
    """
    Probe volume-specific mount config and runtime state.

    Tool availability comes from *mount_tools* at the SSH endpoint level and
    gates which probes run.  This function probes the fstab entry (when
    ``volume.path`` is declared) and the runtime unlock/mount state.  When
    *mount_observation* is available, runtime state is reused instead of
    re-probing over SSH.
    """
    state = (
        _observed_state(mount_observation)
        if mount_observation is not None
        else _probe_runtime_state(
            volume,
            mount,
            container_device(mount),
            mount_tools,
            resolved_endpoints,
            run=run,
        )
        if mount.image is None
        else _probe_image_state(
            volume,
            mount,
            mount.image,
            mount_tools,
            resolved_endpoints,
            run=run,
        )
    )
    fstab = _fstab_check(volume, mount, mount_tools, state, resolved_endpoints, run=run)
    return MountCapabilities(
        has_fstab_entry=fstab[0],
        fstab_target=fstab[1].target if fstab[1] is not None else None,
        fstab_source=fstab[1].source if fstab[1] is not None else None,
        device_present=state.device_present,
        attached=state.attached,
        unlocked=state.unlocked,
        mounted=state.mounted,
        cleartext_device=state.cleartext_device,
        effective_path=state.effective_path,
        image_mountpoints=state.image_mountpoints,
        container_mountpoints=state.container_mountpoints,
        mount_failure_reason=state.failure_reason,
    )


def _fstab_check(
    volume: Volume,
    mount: UdisksMountConfig,
    mount_tools: MountToolCapabilities | None,
    state: _RuntimeState,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> tuple[bool | None, FstabEntry | None]:
    """
    ``(has_matching_entry, entry)`` for the fixed-path (Option A) model.

    ``None`` when not applicable (no declared path) or not checkable (findmnt
    missing — reported at the SSH endpoint level instead of as a false
    mismatch — or failed, which leaves it unknown like the runtime probes).
    An entry whose SOURCE names another device counts as no matching entry:
    udisks would not mount *this* device there.
    """
    if volume.path is None or (
        mount_tools is not None and mount_tools.has_findmnt is not True
    ):
        return None, None
    else:
        try:
            entry = _check_fstab_entry(volume, volume.path, resolved_endpoints, run=run)
        except DeviceProbeError:
            return None, None
        return (
            entry is not None
            and fstab_source_matches(entry.source, mount, state.cleartext_device),
            entry,
        )
