"""
The machine runtime: a machine per worker, both the storage host and the bastion.

On a developer's machine they are VMs, which Lima runs (vms.py). In CI it is the runner
itself (runner.py). Either has its own kernel, udev and systemd, as a real server does,
so nothing here works around a container.
"""

import os
import socket
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from nbkp.config import SshEndpoint
from nbkp.remote.testkit.docker import create_test_ssh_endpoint, wait_for_ssh
from tests._runtimes import Capability, KeyPair, Runtime
from tests._runtimes.machine.beside_volumes import run_pytest_on
from tests._runtimes.machine.provisioning import provisioning_fingerprint
from tests._runtimes.machine.runner import set_up_runner
from tests._runtimes.machine.state import (
    PROJECT_ROOT,
    MachineState,
    provisioned_machines,
)
from tests._runtimes.machine.vms import start_vms
from tests._runtimes.sizing import this_computer, vm_count


class MachineNotStartedError(RuntimeError):
    """The worker's machine was not provisioned from this checkout."""

    def __init__(self, machine: int) -> None:
        super().__init__(
            f"no machine {machine}: start one per worker, with"
            f" `mise run start-test-machines {machine + 1}`",
        )


def start_machines(vms: int | None) -> None:
    """
    Start and provision *vms* VMs or, in CI, set up the runner in their place.

    None stands for as many as this computer takes.
    """
    if _on_runner():
        set_up_runner()
    else:
        start_vms(vms or vm_count(this_computer(sys.platform)))


def provide_machines(_at_most: int | None) -> int:
    """
    Return how many machines are up, starting them first unless all are.

    All of them, even when a suite has work for fewer: the next one may have more.

    Those set up by another version of this checkout's scripts are set up again.
    """
    machines = provisioned_machines()
    fingerprint = provisioning_fingerprint()
    if machines and all(
        machine.was_provisioned_with(fingerprint) and _answers(machine.port())
        for machine in machines
    ):
        return len(machines)
    if _on_runner():
        set_up_runner()
    else:
        count = [str(len(machines))] if machines else []
        # Through mise, which fetches Lima.
        subprocess.run(
            ["mise", "run", "start-test-machines", *count],
            cwd=PROJECT_ROOT,
            check=True,
        )
    return len(provisioned_machines())


def _on_runner() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


def _answers(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return True
    except OSError:
        return False


class MachineHosts:
    """Serves the worker's own machine, which is already running."""

    def __init__(self, worker_id: str) -> None:
        """Pick the machine: `gw1` has the second one, a lone process the first."""
        number = 0 if worker_id == "master" else int(worker_id.removeprefix("gw"))
        self._machine = MachineState(number)
        if not self._machine.is_provisioned():
            raise MachineNotStartedError(number)

    @contextmanager
    def open_key_pair(self) -> Generator[KeyPair]:
        """Provide the key the machine was provisioned with."""
        yield self._machine.key_pair

    @contextmanager
    def open_storage(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Provide the machine."""
        yield self._endpoint("test-server", key_pair)

    @contextmanager
    def open_bastion(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Provide the machine again, whose /etc/hosts names itself `backup-server`."""
        yield self._endpoint("bastion", key_pair)

    def run_pytest_beside_volumes(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run pytest on the machine itself, from a copy of this checkout."""
        return run_pytest_on(self._machine, *args)

    def _endpoint(self, slug: str, key_pair: KeyPair) -> SshEndpoint:
        port = self._machine.port()
        endpoint = create_test_ssh_endpoint(slug, "127.0.0.1", port, key_pair[0])
        wait_for_ssh(endpoint)
        return endpoint


@contextmanager
def _open_machine_hosts(_shared_dir: Path, worker_id: str) -> Generator[MachineHosts]:
    """Provide the hosts, and leave them running for the next run."""
    yield MachineHosts(worker_id)


RUNTIME = Runtime(
    open_hosts=_open_machine_hosts,
    provides=frozenset(
        {
            Capability.STORAGE_HOST,
            Capability.REMOTE_ZFS,
            Capability.LOCAL_BTRFS,
            Capability.LOCAL_XFS,
            Capability.LOCAL_ZFS,
        },
    ),
    provide_workers=provide_machines,
)
