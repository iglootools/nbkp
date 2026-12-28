"""The host that the throwaway drives are plugged in to: a container, or a VM."""

import shutil
import subprocess
from pathlib import Path

from nbkp.chaos.lab import LabError
from nbkp.chaos.layouts import HostKind, polkit_rules
from nbkp.config import SshEndpoint
from nbkp.remote.testkit.lima import as_root_on, delete_vm, ssh_port_of, start_vm
from nbkp.remote.testkit.machine import RootShell, provision_machine
lazy from nbkp.remote.testkit.docker import (
    build_docker_image,
    check_docker,
    create_docker_network,
    create_test_ssh_endpoint,
    generate_ssh_keypair,
    remove_container,
    remove_docker_network,
    start_storage_container,
    wait_for_ssh,
)

_NAME = "nbkp-chaos"
_NETWORK = "nbkp-chaos-net"

# Nothing backs up a database there, and the drives are made later.
_SETTINGS = ("NBKP_SERVICES=no", "NBKP_ZFS=no", "NBKP_DRIVES=no")
_INSTALL_LVM = """
export DEBIAN_FRONTEND=noninteractive
apt-get install -qy --no-install-recommends lvm2 udisks2-lvm2
"""


def start_host(kind: HostKind, folder: Path) -> SshEndpoint:
    """
    Start a storage host, whose key is kept in *folder*.

    Raises :class:`~nbkp.chaos.lab.LabError`,
    :class:`~nbkp.remote.testkit.errors.DockerError`,
    :class:`~nbkp.remote.testkit.errors.SshNotReadyError` or
    :class:`subprocess.CalledProcessError`.
    """
    _require(kind)
    private_key, public_key = generate_ssh_keypair(folder)
    authorized_key = public_key.read_text(encoding="utf-8").strip()
    match kind:
        case HostKind.DOCKER:
            port = _start_container(authorized_key)
        case HostKind.VM:
            port = _start_vm(authorized_key)
    endpoint = create_test_ssh_endpoint("chaos", "127.0.0.1", port, private_key)
    wait_for_ssh(endpoint)
    return endpoint


def stop_host(kind: HostKind) -> None:
    """Remove the host with all its drives, if there is one."""
    _require(kind)
    match kind:
        case HostKind.DOCKER:
            remove_container(_NAME)
            remove_docker_network(_NETWORK)
        case HostKind.VM:
            delete_vm(_NAME, quiet=True)


def _require(kind: HostKind) -> None:
    match kind:
        case HostKind.DOCKER:
            check_docker()
        case HostKind.VM:
            if shutil.which("limactl") is None:
                message = "A VM takes Lima: https://lima-vm.io/docs/installation/"
                raise LabError(message)


def _start_container(authorized_key: str) -> int:
    build_docker_image()
    create_docker_network(_NETWORK)
    return start_storage_container(
        _NAME,
        _NETWORK,
        authorized_key,
        polkit_rules(),
        drives=False,
    )


def _start_vm(authorized_key: str) -> int:
    try:
        start_vm(_NAME, quiet=True)
    except subprocess.CalledProcessError:
        delete_vm(_NAME, quiet=True)
        start_vm(_NAME, quiet=True)
    root = RootShell((*as_root_on(_NAME), "env", *_SETTINGS), quiet=True)
    provision_machine(root, authorized_key, polkit_rules())
    root.run(_INSTALL_LVM)
    return ssh_port_of(_NAME)
