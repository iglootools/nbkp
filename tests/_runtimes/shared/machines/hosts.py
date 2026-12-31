"""Serves the provisioned machines to the tests."""

import socket
import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from nbkp.config import SshEndpoint
from nbkp.remote.testkit.docker import create_test_ssh_endpoint, wait_for_ssh
from tests._runtimes import KeyPair
from tests._runtimes.shared.machines.beside_volumes import run_pytest_on
from tests._runtimes.shared.machines.provisioning import provisioning_fingerprint
from tests._runtimes.shared.machines.state import MachineState, provisioned_machines


class MachineNotStartedError(RuntimeError):
    """The worker's machine was not provisioned from this checkout."""

    def __init__(self, machine: int) -> None:
        super().__init__(
            f"no machine {machine}: start one per worker, with"
            f" `uv run --no-sync iglootools-nbkp test-runtime start {machine + 1}`",
        )


def count_ready_machines() -> int:
    """Return how many machines are up, or 0 when one must be set up again."""
    machines = provisioned_machines()
    fingerprint = provisioning_fingerprint()
    ready = all(
        machine.was_provisioned_with(fingerprint) and _answers(machine.port())
        for machine in machines
    )
    return len(machines) if ready else 0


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
def open_machine_hosts(_shared_dir: Path, worker_id: str) -> Generator[MachineHosts]:
    """Provide the hosts, and leave them running for the next run."""
    yield MachineHosts(worker_id)
