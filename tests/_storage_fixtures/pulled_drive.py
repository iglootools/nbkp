"""A drive of the storage host that a test pulls out while it is in use."""

import uuid
from collections.abc import Generator
from contextlib import contextmanager

from nbkp.config import RemoteVolume, SshEndpoint, UdisksMountConfig
from nbkp.remote.testkit.docker import ssh_run
from nbkp.remote.testkit.throwaway import detach_disk, run_as_root, throwaway_disk

PULLED_DRIVE = "pulled"
"""The name of its disk."""


@contextmanager
def drive_to_pull_out(endpoint: SshEndpoint) -> Generator[RemoteVolume]:
    """Plug in an empty drive, and yield its volume."""
    with throwaway_disk(endpoint, PULLED_DRIVE) as disk:
        fs_uuid = str(uuid.uuid4())
        user = ssh_run(endpoint, ["id", "-u"]).stdout.strip()
        script = (
            f"/usr/sbin/mkfs.ext4 -q -U {fs_uuid} -L nbkp-pulled"
            f" -E root_owner={user}:{user} {disk}"
            f" && udevadm trigger --settle {disk}"
        )
        run_as_root(endpoint, script).check_returncode()
        yield RemoteVolume(
            slug="usb",
            ssh_endpoint="test-server",
            mount=UdisksMountConfig(device_uuid=fs_uuid),
        )


def pull_out(endpoint: SshEndpoint, mountpoint: str) -> None:
    """Pull its cable while it is mounted at *mountpoint*."""
    detach_disk(endpoint, PULLED_DRIVE)
    # What udisks does once it notices, if it did not yet.
    lazily = f"umount -l '{mountpoint}' || true"
    run_as_root(endpoint, lazily).check_returncode()
