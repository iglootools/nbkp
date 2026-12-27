"""A host with a single volume that udisks mounts."""

from nbkp.config import (
    Config,
    LocalVolume,
    SnapshotsConfig,
    SyncEndpoint,
    UdisksMountConfig,
)
from nbkp.mountengine.udisks.hosts import UdisksHost, udisks_hosts

VOLUME = "secret-docs"


def udisks_host(
    mount: UdisksMountConfig,
    *,
    path: str | None = None,
    btrfs: bool = False,
    user: str = "backup",
) -> UdisksHost:
    snapshots = SnapshotsConfig(engine="btrfs") if btrfs else None
    config = Config(
        volumes={VOLUME: LocalVolume(slug=VOLUME, path=path, mount=mount)},
        sync_endpoints={
            "ep": SyncEndpoint(slug="ep", volume=VOLUME, snapshots=snapshots),
        },
    )
    [host] = udisks_hosts(config, {}, user)
    return host
