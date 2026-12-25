"""
The systemd runtime: one VM that is both the storage host and the bastion.

`mise run systemd-vm` starts and provisions it. The VM has its own kernel, udev and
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
    """No VM was provisioned from this checkout."""

    def __init__(self) -> None:
        super().__init__("start the VM first, with `mise run systemd-vm`")


class ParallelRunError(RuntimeError):
    """Several pytest workers would share the VM's one set of volumes."""

    def __init__(self) -> None:
        super().__init__("run the systemd runtime without workers (-n 0)")


class SystemdRuntime:
    """Serves the VM that `mise run systemd-vm` left running."""

    def __init__(self, worker_id: str, state_dir: Path = _STATE_DIR) -> None:
        """Refuse to run in parallel: every test uses the VM's one set of volumes."""
        if worker_id != "master":
            raise ParallelRunError
        self._state_dir = state_dir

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
            raise VmNotStartedError
        port = int(port_file.read_text())
        endpoint = create_test_ssh_endpoint(slug, "127.0.0.1", port, key_pair[0])
        wait_for_ssh(endpoint)
        return endpoint
