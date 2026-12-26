"""
The wsl2 runtime: the WSL2 distribution that runs the tests, on Windows.

It is the storage host and the bastion too, as the runner is for the machine runtime in
CI, and is set up by the same code. What differs is its kernel, Microsoft's, which has
no ZFS, and the Windows drives it sees under /mnt.
"""

import subprocess

from tests._runtimes import Capability, Runtime
from tests._runtimes.shared.machines.hosts import (
    count_ready_machines,
    open_machine_hosts,
)
from tests._runtimes.shared.machines.this_machine import set_up_this_machine


class NotWslError(RuntimeError):
    """The tests do not run in WSL."""

    def __init__(self, virtualization: str) -> None:
        super().__init__(
            "the wsl2 runtime runs the tests inside a WSL2 distribution, but"
            f" `systemd-detect-virt` says: {virtualization}",
        )


def _provide_distribution(_at_most: int | None) -> int:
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
        set_up_this_machine("NBKP_ZFS=no")
    return 1


RUNTIME = Runtime(
    open_hosts=open_machine_hosts,
    provides=frozenset(
        {
            Capability.STORAGE_HOST,
            Capability.LOCAL_BTRFS,
            Capability.LOCAL_XFS,
            Capability.LOCAL_WINDOWS_DRIVE,
        },
    ),
    provide_workers=_provide_distribution,
)
