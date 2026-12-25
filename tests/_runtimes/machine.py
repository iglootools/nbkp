"""
The machine runtime: a machine per worker, both the storage host and the bastion.

On a developer's machine they are VMs, which `mise run machine-vms` starts. In CI it
is the runner itself. Either has its own kernel, udev and systemd, as a real server
does, so nothing here works around a container.
"""

import os
import socket
import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from nbkp.config import SshEndpoint
from nbkp.remote.testkit.docker import create_test_ssh_endpoint, wait_for_ssh
from tests._runtimes import KeyPair

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_STATE_DIR = _PROJECT_ROOT / ".cache" / "test-machine"
_RUN_ON_HOST = Path(__file__).parent / "machine" / "run-on-host.sh"

# Each VM has 2 CPUs and 2 GiB of memory. `mise run machine-vms 8` starts more, for
# a run on a larger machine.
_DEFAULT_VMS = 4


class HostNotStartedError(RuntimeError):
    """The worker's machine was not provisioned from this checkout."""

    def __init__(self, host: int) -> None:
        super().__init__(
            f"no machine {host}: start one per worker, with"
            f" `mise run machine-vms {host + 1}`",
        )


def start_hosts(state_dir: Path = _STATE_DIR) -> int:
    """Return how many machines are up, starting them first if none or not all are."""
    if not _all_answer(_ports(state_dir)):
        task = (
            ["machine-runner"]
            if os.environ.get("GITHUB_ACTIONS") == "true"
            else ["machine-vms", str(_DEFAULT_VMS)]
        )
        subprocess.run(["mise", "run", *task], cwd=_PROJECT_ROOT, check=True)
    return len(_ports(state_dir))


def _ports(state_dir: Path) -> list[int]:
    return [int(path.read_text()) for path in state_dir.glob("*/port")]


def _all_answer(ports: list[int]) -> bool:
    return bool(ports) and all(_answers(port) for port in ports)


def _answers(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            return True
    except OSError:
        return False


class MachineHosts:
    """Serves the worker's own machine, which :func:`start_hosts` left running."""

    def __init__(self, worker_id: str, state_dir: Path = _STATE_DIR) -> None:
        """Pick the machine: `gw1` has the second one, a lone process the first."""
        self._host = 0 if worker_id == "master" else int(worker_id.removeprefix("gw"))
        self._state_dir = state_dir / str(self._host)

    @contextmanager
    def open_key_pair(self) -> Generator[KeyPair]:
        """Provide the key the machine was provisioned with."""
        yield self._state_dir / "id_ed25519", self._state_dir / "id_ed25519.pub"

    @contextmanager
    def open_storage(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Provide the machine."""
        yield self._endpoint("test-server", key_pair)

    @contextmanager
    def open_bastion(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Provide the machine again, whose /etc/hosts names itself `backup-server`."""
        yield self._endpoint("bastion", key_pair)

    def prepare_disks(self, storage: SshEndpoint) -> None:
        """Do nothing: provisioning set the disks up."""

    def run_pytest_on_host(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run pytest on the machine itself, from a copy of this checkout."""
        self._port()
        return subprocess.run(
            [_RUN_ON_HOST, self._state_dir, *args],
            cwd=_PROJECT_ROOT,
            capture_output=True,
            check=False,
            text=True,
        )

    def _port(self) -> int:
        port_file = self._state_dir / "port"
        if not port_file.is_file():
            raise HostNotStartedError(self._host)
        return int(port_file.read_text())

    def _endpoint(self, slug: str, key_pair: KeyPair) -> SshEndpoint:
        endpoint = create_test_ssh_endpoint(
            slug,
            "127.0.0.1",
            self._port(),
            key_pair[0],
        )
        wait_for_ssh(endpoint)
        return endpoint
