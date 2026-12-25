"""
The Docker runtime: a storage and a bastion container per pytest worker.

Containers share the kernel's loop devices, device-mapper and udev, and have no systemd.
The workarounds that takes are here, in the testkit's container specs and in its
entrypoint; "Test runtimes" in docs/guidelines/testing.md lists them.
"""

import contextlib
import fcntl
import os
import sys
import tempfile
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import cast

import docker as dockerlib
import docker.errors as docker_errors
from docker.models.containers import Container
from docker.models.networks import Network

# Deferred: every test run loads this module through the fixtures, and only the Docker
# runtime starts containers.
lazy from testcontainers.core.container import DockerContainer
lazy from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from nbkp.config import SshEndpoint
from nbkp.remote.testkit.docker import (
    DOCKER_DIR,
    SSH_PORT,
    SSH_PORT_ON_LOOPBACK,
    ContainerSpec,
    bastion_container_spec,
    check_docker,
    create_test_ssh_endpoint,
    generate_ssh_keypair,
    ssh_exec,
    storage_container_spec,
    wait_for_ssh,
)
from tests._runtimes import KeyPair
from tests.docker_images import provide_image

_TEST_IMAGE_TAG = "nbkp-test-server:latest"


@contextlib.contextmanager
def open_docker_runtime(shared_dir: Path, worker_id: str) -> Generator[DockerRuntime]:
    """
    Build the image and create a network, for as long as the block.

    *shared_dir* is common to the workers of this run, and to no other run. Without a
    Docker daemon this fails, never skips: the suites run through their own mise tasks,
    where a skip would pass a run that tested nothing.
    """
    check_docker()
    _set_reaper_docker_socket()
    _build_image_once(shared_dir, worker_id)
    with _open_network() as network:
        yield DockerRuntime(network)


class DockerRuntime:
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
        spec = storage_container_spec(key_pair[1].read_text(), luks_mapper_name=mapper)
        with self.open_container(spec, aliases=["backup-server"]) as container:
            yield _wait_for_endpoint("test-server", container, key_pair)

    @contextlib.contextmanager
    def open_bastion(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Start a bastion container."""
        spec = bastion_container_spec(key_pair[1].read_text())
        with self.open_container(spec) as container:
            yield _wait_for_endpoint("bastion", container, key_pair)

    def prepare_disks(self, storage: SshEndpoint) -> None:
        """Create the volumes on first use: it takes 5 to 10 seconds."""
        result = ssh_exec(storage, "sudo /setup-luks.sh", check=False)
        # Fails, never skips: a skip would pass a run that tested no encryption.
        assert result.returncode == 0, result.stderr

    @contextlib.contextmanager
    def open_container(
        self,
        spec: ContainerSpec,
        *,
        aliases: list[str] | None = None,
    ) -> Generator[DockerContainer]:
        """Run a container from *spec* on the network, once its sshd listens."""
        container = (
            DockerContainer(_TEST_IMAGE_TAG)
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
        # receives as is, so sshd is on loopback, as the demo publishes it.
        container.ports[SSH_PORT] = SSH_PORT_ON_LOOPBACK  # ty: ignore[invalid-assignment] -- testcontainers types the host side as a port alone, though it passes it to Docker's SDK, which also takes (address, port)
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


def _set_reaper_docker_socket() -> None:
    """
    Tell testcontainers which Docker socket its cleanup container mounts.

    It mounts the socket the client connects to. On a Mac that path belongs to the
    host, while the daemon resolves mounts in its VM, where the socket is always at
    the standard path. Docker Desktop translates the host's path; Colima fails.
    """
    if sys.platform == "darwin":
        os.environ.setdefault(
            "TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE",
            "/var/run/docker.sock",
        )


def _build_image_once(shared_dir: Path, worker_id: str) -> None:
    """
    Build the image in the first worker, while the others wait for it.

    Concurrent builds of one tag race inside the Docker daemon ("already exists, but
    accessing it also failed").
    """
    if worker_id == "master":
        provide_image(_TEST_IMAGE_TAG, DOCKER_DIR)
    else:
        built = shared_dir / "docker-image.built"
        with (shared_dir / "docker-image.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not built.exists():
                provide_image(_TEST_IMAGE_TAG, DOCKER_DIR)
                built.touch()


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
for img in /srv/*.img; do
    for dev in $(losetup -j "$img" -O NAME -n 2>/dev/null); do
        losetup -d "$dev" 2>/dev/null || true
    done
done
"""
    # Best-effort cleanup — never fail teardown over a leaked loop.
    with contextlib.suppress(Exception):
        wrapped.exec_run(["bash", "-c", script])
