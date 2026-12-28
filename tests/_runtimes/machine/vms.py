"""
The VMs that stand for the machines on a developer's machine, with Lima.

They are disposable: `limactl delete --force nbkp-test-machine-0` removes the first, and
the next start makes a new one.
"""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from nbkp.remote.testkit.lima import as_root_on, delete_vm, ssh_port_of, start_vm
from tests._runtimes.shared.machines.provisioning import provision
from tests._runtimes.shared.machines.state import MachineState, forget_machines

VM_PREFIX = "nbkp-test-machine-"
"""What the name of every VM starts with, before its number."""


def start_vms(count: int) -> None:
    """Start and provision *count* VMs, creating those that do not exist."""
    forget_machines()
    # The first one alone: it downloads the image, which the others then share.
    _start(0)
    with ThreadPoolExecutor(max_workers=count) as pool:
        first = pool.submit(_provision, 0)
        others = [pool.submit(_start_and_provision, vm) for vm in range(1, count)]
    for vm in [first, *others]:
        vm.result()


def _start_and_provision(vm: int) -> None:
    _start(vm)
    _provision(vm)


def _start(vm: int) -> None:
    """
    Start a VM, replacing one that does not.

    On a Mac, one of several VMs that start at once sometimes never boots: its serial
    log stays empty. It holds nothing worth keeping.
    """
    try:
        start_vm(_name(vm))
    except subprocess.CalledProcessError:
        print(f"VM {vm} did not start: replacing it.", file=sys.stderr)  # noqa: T201 -- progress of a slow start
        delete_vm(_name(vm))
        start_vm(_name(vm))


def _provision(vm: int) -> None:
    provision(MachineState(vm), ssh_port_of(_name(vm)), as_root_on(_name(vm)))


def _name(vm: int) -> str:
    return f"{VM_PREFIX}{vm}"
