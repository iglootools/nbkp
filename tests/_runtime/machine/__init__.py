"""
The machine runtime: a machine per worker, both the storage host and the bastion.

On a developer's machine they are VMs, which Lima runs (vms.py). In CI it is the runner
itself. Either has its own kernel, udev and systemd, as a real server does, so nothing
here works around a container.
"""

import os
import subprocess
import sys

from tests._runtime import Capability, Runtime, SuiteDemand
from tests._runtime.machine.vms import start_vms
from tests._runtime.shared.machines.hosts import (
    count_ready_machines,
    open_machine_hosts,
)
from tests._runtime.shared.machines.state import PROJECT_ROOT, provisioned_machines
from tests._runtime.shared.machines.this_machine import set_up_this_machine
from tests._runtime.sizing import this_computer, vm_count

_WITHOUT_EXTRAS = (
    *("NBKP_SERVICES=no", "NBKP_ZFS=no"),
    *("NBKP_VERACRYPT=no", "NBKP_LVM=no"),
)


def start_machines(vms: int | None) -> None:
    """
    Start and provision *vms* VMs or, in CI, set up the runner in their place.

    None stands for as many as this computer takes.
    """
    if _on_runner():
        set_up_this_machine()
    else:
        start_vms(vms or vm_count(this_computer(sys.platform)))


def provide_machines(demand: SuiteDemand) -> int:
    """
    Return how many machines are up, starting them first unless all are.

    All of them, even when a suite has work for fewer: the next one may have more.

    Those set up by another version of this checkout's scripts are set up again.

    A VM always gets the extras, since the next suite may use them. The runner gets
    those of the one suite its job runs.
    """
    if ready := count_ready_machines():
        return ready
    if _on_runner():
        set_up_this_machine(*(() if demand.extras else _WITHOUT_EXTRAS))
    else:
        machines = provisioned_machines()
        count = [str(len(machines))] if machines else []
        # Through mise, which fetches Lima.
        subprocess.run(
            [
                *("mise", "exec", "--", "uv", "run", "--no-sync"),
                *("iglootools-nbkp", "test-runtime", "start", *count),
            ],
            cwd=PROJECT_ROOT,
            check=True,
        )
    return len(provisioned_machines())


def _on_runner() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


RUNTIME = Runtime(
    open_hosts=open_machine_hosts,
    provides=frozenset(
        {
            Capability.STORAGE_HOST,
            Capability.REMOTE_FSCRYPT,
            Capability.THROWAWAY_DISKS,
            Capability.REMOTE_ZFS,
            Capability.REMOTE_VERACRYPT,
            Capability.REMOTE_LVM,
            Capability.REMOTE_INNER_PARTITIONS,
            Capability.LOCAL_BTRFS,
            Capability.LOCAL_XFS,
            Capability.LOCAL_ZFS,
        },
    ),
    provide_workers=provide_machines,
)
