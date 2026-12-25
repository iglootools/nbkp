"""
The systemd runtime: a VM per worker, both the storage host and the bastion.

`mise run systemd-vm` starts and provisions them. A VM has its own kernel, udev and
systemd, as a real server does, so nothing here works around a container.
"""

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from nbkp.config import SshEndpoint
from nbkp.remote.testkit.docker import create_test_ssh_endpoint, wait_for_ssh
from tests._runtimes import KeyPair

_STATE_DIR = Path(__file__).resolve().parents[2] / ".cache" / "systemd-vm"


class VmNotStartedError(RuntimeError):
    """The worker's VM was not provisioned from this checkout."""

    def __init__(self, vm: int) -> None:
        super().__init__(
            f"no VM {vm}: start one per worker, with `mise run systemd-vm {vm + 1}`",
        )


class SystemdRuntime:
    """Serves the worker's own VM, which `mise run systemd-vm` left running."""

    def __init__(self, worker_id: str, state_dir: Path = _STATE_DIR) -> None:
        """Pick the VM: `gw1` has the second one, a run without workers the first."""
        self._vm = 0 if worker_id == "master" else int(worker_id.removeprefix("gw"))
        self._state_dir = state_dir / str(self._vm)

    @contextmanager
    def open_key_pair(self) -> Generator[KeyPair]:
        """Provide the key the VM was provisioned with."""
        yield self._state_dir / "id_ed25519", self._state_dir / "id_ed25519.pub"

    @contextmanager
    def open_storage(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Provide the VM."""
        yield self._endpoint("test-server", key_pair)

    @contextmanager
    def open_bastion(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Provide the VM again, whose /etc/hosts names itself `backup-server`."""
        yield self._endpoint("bastion", key_pair)

    def prepare_disks(self, storage: SshEndpoint) -> None:
        """Do nothing: provisioning set the disks up."""

    def _endpoint(self, slug: str, key_pair: KeyPair) -> SshEndpoint:
        port_file = self._state_dir / "port"
        if not port_file.is_file():
            raise VmNotStartedError(self._vm)
        port = int(port_file.read_text())
        endpoint = create_test_ssh_endpoint(slug, "127.0.0.1", port, key_pair[0])
        wait_for_ssh(endpoint)
        return endpoint
