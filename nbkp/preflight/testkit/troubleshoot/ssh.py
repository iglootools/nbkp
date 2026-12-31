"""Host tool sets the scenarios' SSH endpoint statuses are built from."""

from nbkp.config import SnapshotEngine, SshEndpointSlug
from nbkp.disks import MountToolCapabilities
from nbkp.preflight import (
    HostToolCapabilities,
    SshEndpointDiagnostics,
    SshEndpointStatus,
    SshEndpointToolNeeds,
)

HOST_TOOLS = HostToolCapabilities(
    has_rsync=True,
    rsync_version_ok=True,
    has_btrfs=False,
    has_stat=True,
    has_findmnt=True,
)
BTRFS_HOST_TOOLS = HOST_TOOLS.model_copy(update={"has_btrfs": True})
ZFS_HOST_TOOLS = HOST_TOOLS.model_copy(update={"has_zfs": True})

MACOS_TOOLS = MountToolCapabilities(
    has_diskutil=True,
    macos_version="27.3.1",
    macos_supported=True,
)

UDISKS_TOOLS = MountToolCapabilities(
    has_udisksctl=True,
    udisksd_running=True,
    has_findmnt=True,
    has_lsblk=True,
    has_udevadm=True,
)

_NO_NEEDS = SshEndpointToolNeeds()
MOUNT_NEEDS = SshEndpointToolNeeds(mount_engines=frozenset({"udisks"}))
DISK_IMAGE_NEEDS = SshEndpointToolNeeds(mount_engines=frozenset({"disk-image"}))
FSCRYPT_NEEDS = SshEndpointToolNeeds(mount_engines=frozenset({"fscrypt"}))
GOCRYPTFS_NEEDS = SshEndpointToolNeeds(mount_engines=frozenset({"gocryptfs"}))
GOCRYPTFS_TOOLS = MountToolCapabilities(
    has_gocryptfs=True,
    has_fusermount=True,
    has_findmnt=True,
)
VERACRYPT_NEEDS = SshEndpointToolNeeds(mount_engines=frozenset({"veracrypt"}))
BTRFS_SNAPSHOT_NEEDS = SshEndpointToolNeeds(
    snapshot_engines=frozenset({"btrfs"}),
)


def localhost_status(
    *,
    host_tools: HostToolCapabilities = HOST_TOOLS,
    mount_tools: MountToolCapabilities | None = None,
    needs: SshEndpointToolNeeds = _NO_NEEDS,
) -> SshEndpointStatus:
    """Return the ``localhost`` endpoint status, with the given tools and *needs*."""
    return SshEndpointStatus.from_diagnostics(
        slug=SshEndpointSlug("localhost"),
        diagnostics=SshEndpointDiagnostics(
            host_tools=host_tools,
            mount_tools=mount_tools,
        ),
        needs=needs,
    )


def nas_status(
    host_tools: HostToolCapabilities,
    *,
    engines: tuple[SnapshotEngine, ...] = (),
    has_rsync_syncs: bool = True,
) -> SshEndpointStatus:
    """Return the reachable ``nas`` endpoint, with *host_tools* installed."""
    return SshEndpointStatus.from_diagnostics(
        slug=SshEndpointSlug("nas"),
        diagnostics=SshEndpointDiagnostics(ssh_reachable=True, host_tools=host_tools),
        needs=SshEndpointToolNeeds(
            snapshot_engines=frozenset(engines),
            has_rsync_syncs=has_rsync_syncs,
        ),
    )
