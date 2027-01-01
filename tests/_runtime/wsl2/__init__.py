"""
The wsl2 runtime: the WSL2 distribution that runs the tests, on Windows.

It is the storage host and the bastion too, as the runner is for the machine runtime in
CI, and is set up by the same code. What differs is its kernel, Microsoft's, which has
no ZFS and encrypts no folders of ext4, and the Windows drives it sees under /mnt.
"""

import subprocess
from pathlib import Path

from tests._runtime import Capability, Runtime, SuiteDemand
from tests._runtime.shared.machines.hosts import (
    count_ready_machines,
    open_machine_hosts,
)
from tests._runtime.shared.machines.this_machine import set_up_this_machine

WITHOUT_PERMISSIONS = Path("/mnt/nbkp-without-permissions")
"""Where C: is mounted without the ``metadata`` option, which keeps permissions."""


class NotWslError(RuntimeError):
    """The tests do not run in WSL."""

    def __init__(self, virtualization: str) -> None:
        super().__init__(
            "the wsl2 runtime runs the tests inside a WSL2 distribution, but"
            f" `systemd-detect-virt` says: {virtualization}",
        )


def _provide_distribution(_demand: SuiteDemand) -> int:
    """Set up the distribution unless it is already, and return its one worker."""
    virtualization = subprocess.run(
        ["systemd-detect-virt"],
        check=False,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout.strip()
    if virtualization != "wsl":
        raise NotWslError(virtualization)
    if not count_ready_machines():
        set_up_this_machine(
            "NBKP_ZFS=no",
            "NBKP_VERACRYPT=no",
            "NBKP_LVM=no",
        )
        _mount_drive_without_permissions()
    return 1


def _mount_drive_without_permissions() -> None:
    """Mount C: a second time, as WSL does by default, for the user of the tests."""
    mount = (
        f"mkdir -p {WITHOUT_PERMISSIONS} && mount -t drvfs C: {WITHOUT_PERMISSIONS}"
        ' -o "uid=$(id -u testuser),gid=$(id -g testuser)"'
    )
    subprocess.run(["sudo", "bash", "-c", mount], check=True)


RUNTIME = Runtime(
    open_hosts=open_machine_hosts,
    provides=frozenset(
        {
            Capability.STORAGE_HOST,
            Capability.THROWAWAY_DISKS,
            Capability.LOCAL_BTRFS,
            Capability.LOCAL_XFS,
            Capability.LOCAL_WINDOWS_DRIVE,
            Capability.WINDOWS_DISK,
            Capability.KEYRING,
        },
    ),
    provide_workers=_provide_distribution,
)
