"""Which engine mounts a volume, and what the engines need of a host."""

import shutil
from collections.abc import Collection
from typing import Literal, Protocol, assert_never

from nbkp.config import (
    ApfsMountConfig,
    DiskImageMountConfig,
    FscryptMountConfig,
    GocryptfsMountConfig,
    MountConfig,
    MountEngineName,
    UdisksMountConfig,
    VeraCryptMountConfig,
    Volume,
)
from nbkp.mountengine.apfs import drive as apfs_drive
from nbkp.mountengine.apfs.engine import apfs_engine
from nbkp.mountengine.attached import AttachedDisk
from nbkp.mountengine.capabilities import MountToolCapabilities
from nbkp.mountengine.comparison import BlockDevice
from nbkp.mountengine.diskimage.engine import disk_image_engine
from nbkp.mountengine.engine import MountEngine
from nbkp.mountengine.fscrypt.checks import probe_fscrypt_tools
from nbkp.mountengine.fscrypt.engine import fscrypt_engine
from nbkp.mountengine.gocryptfs.checks import probe_gocryptfs_tools
from nbkp.mountengine.gocryptfs.engine import gocryptfs_engine
from nbkp.mountengine.macos import probe_macos_tools
from nbkp.mountengine.udisks import drive as udisks_drive
from nbkp.mountengine.udisks.checks import probe_mount_tools as probe_udisks_tools
from nbkp.mountengine.udisks.engine import UdisksEngine
from nbkp.mountengine.veracrypt.checks import probe_veracrypt_tools
from nbkp.mountengine.veracrypt.engine import veracrypt_engine
from nbkp.remote.dispatch import VolumeCommandRunner, WhichFn, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints

type DriveEngineName = Literal["udisks", "apfs"]
"""An engine that mounts drives, and so can list those of a host."""


class _ProbeToolsFn(Protocol):
    """Reads which of an engine's tools a host has."""

    def __call__(
        self,
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        run: VolumeCommandRunner,
        which: WhichFn,
    ) -> MountToolCapabilities: ...


def engine_of(mount: MountConfig) -> MountEngine:
    """Return the engine that mounts a volume configured as *mount*."""
    match mount:
        case UdisksMountConfig():
            return UdisksEngine(mount)
        case ApfsMountConfig():
            return apfs_engine(mount)
        case DiskImageMountConfig():
            return disk_image_engine(mount)
        case VeraCryptMountConfig():
            return veracrypt_engine(mount)
        case GocryptfsMountConfig():
            return gocryptfs_engine(mount)
        case FscryptMountConfig():
            return fscrypt_engine(mount)
        case _:
            assert_never(mount)


def probe_mount_tools(
    engines: Collection[MountEngineName],
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
    which: WhichFn = shutil.which,
) -> MountToolCapabilities:
    """Return which of the tools that *engines* use the host of *volume* has."""
    probes = {_probe_of(engine) for engine in engines}
    found = [
        probe(volume, resolved_endpoints, run=run, which=which) for probe in probes
    ]
    return MountToolCapabilities.model_validate(
        {
            name: value
            for tools in found
            for name, value in tools.model_dump(exclude_none=True).items()
        },
    )


def _probe_of(engine: MountEngineName) -> _ProbeToolsFn:
    match engine:
        case "udisks":
            return probe_udisks_tools
        case "apfs" | "disk-image":
            return probe_macos_tools
        case "veracrypt":
            return probe_veracrypt_tools
        case "gocryptfs":
            return probe_gocryptfs_tools
        case "fscrypt":
            return probe_fscrypt_tools
        case _:
            assert_never(engine)


def local_drive_engine(platform: str) -> DriveEngineName | None:
    """Return the engine for the drives of this machine, which runs *platform*."""
    match platform:
        case "linux":
            return "udisks"
        case "darwin":
            return "apfs"
        case _:
            return None


def list_disks(
    engine: DriveEngineName,
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> list[AttachedDisk]:
    """
    Return the disks of the host of *volume*, whose drives *engine* mounts.

    Raises :class:`~nbkp.mountengine.errors.DeviceProbeError` when a probe fails.
    """
    match engine:
        case "udisks":
            return udisks_drive.list_disks(volume, resolved_endpoints, run=run)
        case "apfs":
            return apfs_drive.list_disks(volume, resolved_endpoints, run=run)


def volumes_on(engine: DriveEngineName, disk: AttachedDisk) -> tuple[BlockDevice, ...]:
    """Return what *disk* holds that *engine* could mount as a volume."""
    match engine:
        case "udisks":
            return udisks_drive.volumes_on(disk)
        case "apfs":
            return apfs_drive.volumes_on(disk)


def holds_volume(device: BlockDevice, mount: MountConfig) -> bool:
    """Return whether *device* is the one of a drive that *mount* is found by."""
    match mount:
        case UdisksMountConfig():
            return udisks_drive.holds_volume(device, mount)
        case ApfsMountConfig():
            return apfs_drive.holds_volume(device, mount)
        case (
            DiskImageMountConfig()
            | VeraCryptMountConfig()
            | GocryptfsMountConfig()
            | FscryptMountConfig()
        ):
            return False
