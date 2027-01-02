"""
The docker-nosystemd runtime: a storage and a bastion container per pytest worker.

Containers share the kernel's loop devices, device-mapper and udev, and have no systemd.
The workarounds that takes are in this directory; docs/test-runtimes.md lists them.
"""

import contextlib
import os
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import docker as dockerlib
import docker.errors as docker_errors
from docker.models.containers import Container
from docker.models.networks import Network

# Deferred: every test run loads this module through the fixtures, and only this
# runtime uses testcontainers.
lazy from testcontainers.core.container import DockerContainer
lazy from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from nbkp.config import SshEndpoint
from nbkp.remote.testkit.constants import (
    LUKS_PASSPHRASE,
    REMOTE_BACKUP_PATH,
    REMOTE_BTRFS_ENCRYPTED_PATH,
    REMOTE_BTRFS_PATH,
    REMOTE_NTFS_PATH,
    REMOTE_XFS_NO_REFLINK_PATH,
    REMOTE_XFS_PATH,
)
from nbkp.remote.testkit.docker import (
    DEVICE_LINKS_TMPFS,
    SSH_PORT,
    WEB_PORT,
    check_docker,
    create_test_ssh_endpoint,
    free_ports_on_loopback,
    generate_ssh_keypair,
    ssh_exec,
    wait_for_ssh,
)
from tests._runtime import Capability, KeyPair, Runtime
from tests._runtime.shared.docker_images import provide_image_once
from tests._runtime.shared.docker_workers import provide_docker_workers
from tests._runtime.shared.local_volumes_container import run_pytest_in_container

_DOCKERFILE = Path(__file__).resolve().parent / "Dockerfile"
_IMAGE_TAG = "nbkp-test-nosystemd:latest"


@contextlib.contextmanager
def open_docker_nosystemd_hosts(
    shared_dir: Path,
    worker_id: str,
) -> Generator[DockerNosystemdHosts]:
    """
    Build the image and create a network, for as long as the block.

    *shared_dir* is common to the workers of this run, and to no other run. Without a
    Docker daemon this fails, never skips: each suite is a check of its own,
    where a skip would pass a run that tested nothing.
    """
    check_docker()
    _set_docker_socket_for_cleanup()
    provide_image_once(
        shared_dir,
        worker_id,
        _IMAGE_TAG,
        "--file",
        _DOCKERFILE,
        _DOCKERFILE.parents[3],
    )
    with _open_network() as network:
        yield DockerNosystemdHosts(network)


@dataclass(frozen=True)
class _ContainerSpec:
    """*binds* maps each host path to its container path and mode (``ro`` or ``rw``)."""

    environment: dict[str, str]
    binds: dict[str, tuple[str, str]]
    privileged: bool = False


def _storage_container_spec(authorized_key: str, luks_mapper: str) -> _ContainerSpec:
    # The key is passed as text: a bind mount needs the daemon to see the host's
    # temporary directory, which Colima's VM does not by default, and Docker then mounts
    # an empty directory instead.
    return _ContainerSpec(
        environment={
            "NBKP_AUTHORIZED_KEY": authorized_key,
            "NBKP_BACKUP_PATH": REMOTE_BACKUP_PATH,
            "NBKP_BTRFS_PATH": REMOTE_BTRFS_PATH,
            "NBKP_BTRFS_ENCRYPTED_PATH": REMOTE_BTRFS_ENCRYPTED_PATH,
            "NBKP_XFS_PATH": REMOTE_XFS_PATH,
            "NBKP_XFS_NO_REFLINK_PATH": REMOTE_XFS_NO_REFLINK_PATH,
            "NBKP_NTFS_PATH": REMOTE_NTFS_PATH,
            "NBKP_LUKS_PASSPHRASE": LUKS_PASSPHRASE,
            "NBKP_LUKS_MAPPER_NAME": luks_mapper,
        },
        binds={
            # In a /dev of its own, an unlocked device has no node. Not /run/udev, which
            # each container's udev has to itself.
            # See "Parallel test execution" in docs/guidelines/testing.md.
            "/dev": ("/dev", "rw"),
        },
        privileged=True,
    )


def _bastion_container_spec(authorized_key: str) -> _ContainerSpec:
    """Return the spec of the same image running sshd alone, as a jump proxy."""
    return _ContainerSpec(
        environment={"NBKP_AUTHORIZED_KEY": authorized_key, "NBKP_BASTION_ONLY": "1"},
        binds={},
    )


class DockerNosystemdHosts:
    """Starts the containers on *network*, from the image already built."""

    def __init__(self, network: Network) -> None:
        self._network = network

    @contextlib.contextmanager
    def open_key_pair(self) -> Generator[KeyPair]:
        """Generate a key pair for this session."""
        with tempfile.TemporaryDirectory(prefix="nbkp-test-ssh-") as directory:
            yield generate_ssh_keypair(Path(directory))

    @contextlib.contextmanager
    def open_storage(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Start a storage container."""
        # Containers share the kernel's device-mapper names, so a fixed one would
        # collide between workers.
        mapper = f"test-enc-{uuid.uuid4().hex[:12]}"
        spec = _storage_container_spec(key_pair[1].read_text(), mapper)
        with self._open_container(spec, aliases=["backup-server"]) as container:
            endpoint = _wait_for_endpoint("test-server", container, key_pair)
            _set_up_disks(endpoint)
            yield endpoint

    @contextlib.contextmanager
    def open_bastion(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Start a bastion container."""
        spec = _bastion_container_spec(key_pair[1].read_text())
        with self._open_container(spec) as container:
            yield _wait_for_endpoint("bastion", container, key_pair)

    def run_pytest_beside_volumes(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run pytest in a container of its own (:mod:`.local_volumes_container`)."""
        return run_pytest_in_container(*args)

    @contextlib.contextmanager
    def _open_container(
        self,
        spec: _ContainerSpec,
        *,
        aliases: list[str] | None = None,
    ) -> Generator[DockerContainer]:
        """Run a container from *spec* on the network, once its sshd listens."""
        container = (
            DockerContainer(_IMAGE_TAG)
            .with_kwargs(privileged=spec.privileged)
            # Generous startup timeout: the entrypoint formats a btrfs loop image and
            # brings up dbus/udevd/udisksd before sshd logs "Server listening".  On a
            # loaded machine (or when several test containers boot back-to-back) the
            # default 30s is too tight and trips a spurious startup TimeoutError.
            .waiting_for(
                LogMessageWaitStrategy("Server listening").with_startup_timeout(90),
            )
        )
        # with_bind_ports takes a port, not an address: set the binding Docker's SDK
        # receives as is, so each is on loopback, as the demo publishes it.
        for port, binding in free_ports_on_loopback(SSH_PORT, WEB_PORT).items():
            container.ports[port] = binding  # ty: ignore[invalid-assignment] -- testcontainers types the host side as a port alone, though it passes it to Docker's SDK, which also takes (address, port)
        if spec.privileged:
            for path, options in DEVICE_LINKS_TMPFS.items():
                container = container.with_tmpfs_mount(path, options)
        for host, (path, mode) in spec.binds.items():
            container = container.with_volume_mapping(host, path, mode)
        for key, value in spec.environment.items():
            container = container.with_env(key, value)
        with container:
            wrapped = container.get_wrapped_container()
            self._network.connect(wrapped, aliases=aliases)
            try:
                yield container
            finally:
                _detach_loop_devices(wrapped)


def _set_up_disks(storage: SshEndpoint) -> None:
    result = ssh_exec(storage, "sudo /setup-luks.sh", check=False)
    # Fails, never skips: a skip would pass a run that tested no encryption.
    assert result.returncode == 0, result.stderr


def _wait_for_endpoint(
    slug: str,
    container: DockerContainer,
    key_pair: KeyPair,
) -> SshEndpoint:
    endpoint = create_test_ssh_endpoint(
        slug,
        container.get_container_host_ip(),
        int(container.get_exposed_port(22)),
        key_pair[0],
    )
    wait_for_ssh(endpoint, timeout_seconds=30)
    return endpoint


def _set_docker_socket_for_cleanup() -> None:
    """
    Let testcontainers start its cleanup container on Colima.

    That container removes the test containers if the run is killed. To do so, it
    needs Docker's socket, a file testcontainers shares with it. On a Mac, Docker runs
    in a Linux VM, so the file has one path on the Mac and another in the VM.
    testcontainers gives the Mac's path, which Colima cannot find, and no test starts.
    So give it the path in the VM, which works on Docker Desktop too.
    """
    if sys.platform == "darwin":
        os.environ.setdefault(
            "TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE",
            "/var/run/docker.sock",
        )


@contextlib.contextmanager
def _open_network() -> Generator[Network]:
    """Create a Docker bridge network for the bastion to reach the storage container."""
    client = dockerlib.from_env()
    name = f"nbkp-test-{uuid.uuid4().hex[:8]}"
    network = client.networks.create(name, driver="bridge")

    # docker leaves create() unannotated; retire the cast when it annotates it.
    yield cast("Network", network)

    with contextlib.suppress(docker_errors.APIError):
        network.remove()


def _detach_loop_devices(wrapped: Container) -> None:
    """
    Detach this container's loop devices before it is destroyed.

    The images of the volumes nbkp mounts itself are attached with an
    explicit ``losetup`` (they need a stable ``/dev/disk/by-uuid`` entry for
    the production mount path), which — unlike a ``mount -o loop`` — does not
    carry the autoclear flag and therefore would leak a loop device on
    the shared host VM kernel every time this container stops. Across
    repeated local runs those leaked loops accumulate and eventually
    exhaust the pool. Every image in ``/srv`` is covered, so that one added
    later cannot be forgotten here.

    We match loops by backing file: ``losetup -j`` associates by the
    file's device+inode, so from inside this container it resolves to
    *this* container's images only — sibling containers running
    concurrently (under pytest-xdist) back different inodes and are left
    untouched. Run as root via ``docker exec`` (the SSH user is
    unprivileged and ``losetup`` is not in the test sudoers allowlist).
    """
    script = r"""
mapper=$(cat /srv/luks-mapper-name 2>/dev/null || true)
[ -n "$mapper" ] && cryptsetup close "$mapper" 2>/dev/null || true
for img in /srv/*.img /var/lib/nbkp-throwaway/*/*.img; do
    for dev in $(losetup -j "$img" -O NAME -n 2>/dev/null); do
        losetup -d "$dev" 2>/dev/null || true
    done
done
"""
    # Best-effort cleanup — never fail teardown over a leaked loop.
    with contextlib.suppress(Exception):
        wrapped.exec_run(["bash", "-c", script])


RUNTIME = Runtime(
    open_hosts=open_docker_nosystemd_hosts,
    provides=frozenset(
        {
            Capability.STORAGE_HOST,
            Capability.REMOTE_FSCRYPT,
            Capability.THROWAWAY_DISKS,
            Capability.REMOTE_S3,
            Capability.REMOTE_FORGEJO,
            Capability.LOCAL_BTRFS,
            Capability.LOCAL_XFS,
        },
    ),
    provide_workers=provide_docker_workers,
)
