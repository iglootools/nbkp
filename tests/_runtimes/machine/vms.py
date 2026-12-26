"""
The VMs that stand for the machines on a developer's machine, with Lima.

They are disposable: `limactl delete --force nbkp-test-machine-0` removes the first, and
the next start makes a new one.
"""

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from tests._runtimes.shared.machines.provisioning import provision
from tests._runtimes.shared.machines.state import MachineState, forget_machines

# The Ubuntu of GitHub's ubuntu-latest runner, on which CI runs the same tests.
UBUNTU = "ubuntu-26.04"
_TEMPLATE = f"template:{UBUNTU}"

VM_PREFIX = "nbkp-test-machine-"
"""What the name of every VM starts with, before its number."""

_START = [
    *("limactl", "start", "--tty=false"),
    # Lima waits 10 minutes by default. A VM that starts at all does within one.
    *("--timeout", "3m"),
]
_NEW_VM = [
    *("--cpus", "2", "--memory", "2", "--disk", "20", "--containerd", "none"),
    # None of the host's directories: the tests only use SSH.
    "--mount-none",
    # Over TCP, as with a real server: over vsock, systemd starts an sshd for each
    # connection, and some were dropped.
    *("--set", ".ssh.overVsock = false"),
    # Lima forwards every port a server listens on, and would take PostgreSQL's and
    # MariaDB's on this computer.
    *("--set", '.portForwards = [{"guestPortRange": [1, 65535], "ignore": true}]'),
]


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
        _start_once(vm)
    except subprocess.CalledProcessError:
        print(f"VM {vm} did not start: replacing it.", file=sys.stderr)  # noqa: T201 -- progress of a slow start
        subprocess.run(["limactl", "delete", "--force", _name(vm)], check=True)
        _start_once(vm)


def _start_once(vm: int) -> None:
    exists = _name(vm) in _limactl("list", "--quiet").splitlines()
    arguments = [_name(vm)] if exists else ["--name", _name(vm), *_NEW_VM, _TEMPLATE]
    subprocess.run([*_START, *arguments], check=True)


def _provision(vm: int) -> None:
    port = int(_limactl("list", "--format", "{{.SSHLocalPort}}", _name(vm)))
    as_root = ["limactl", "shell", "--workdir", "/", _name(vm), "sudo"]
    provision(MachineState(vm), port, as_root)


def _name(vm: int) -> str:
    return f"{VM_PREFIX}{vm}"


def _limactl(*arguments: str) -> str:
    return subprocess.run(
        ["limactl", *arguments],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout
