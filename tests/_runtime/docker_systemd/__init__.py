"""
The docker-systemd runtime: a container per worker that boots systemd.

It and its bastion are those of `nbkp demo seed --docker`, started by the same code: the
Docker SDK, not testcontainers, on which the demo must not depend. Its services start as
on a server. What is left to work around is what containers share: the kernel's loop
devices and device-mapper names, and `/dev`.
"""

import contextlib
import subprocess
import tempfile
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

import docker as dockerlib
import docker.errors as docker_errors

from nbkp.config import SshEndpoint
from nbkp.disks import UdisksFeature, generate_polkit_rules
from nbkp.remote.testkit.constants import DOCKER_DIR
from nbkp.remote.testkit.docker import (
    IMAGE_TAG,
    check_docker,
    create_docker_network,
    create_test_ssh_endpoint,
    generate_ssh_keypair,
    remove_container,
    start_bastion_container,
    start_storage_container,
    wait_for_ssh,
    write_in_container,
)
from tests._runtime import Capability, KeyPair, Runtime
from tests._runtime.shared.docker_images import provide_image_once
from tests._runtime.shared.docker_workers import provide_docker_workers
from tests._runtime.shared.local_volumes_container import run_pytest_in_container

_SHARED = Path(__file__).resolve().parents[1] / "shared"


@contextmanager
def open_docker_systemd_hosts(
    shared_dir: Path,
    worker_id: str,
) -> Generator[DockerSystemdHosts]:
    """Build the image and create a network, for as long as the block."""
    check_docker()
    provide_image_once(shared_dir, worker_id, IMAGE_TAG, DOCKER_DIR)
    network = create_docker_network(f"nbkp-test-{uuid.uuid4().hex[:8]}")
    try:
        yield DockerSystemdHosts(network)
    finally:
        with contextlib.suppress(docker_errors.APIError):
            dockerlib.from_env().networks.get(network).remove()


class DockerSystemdHosts:
    """Starts the containers on *network*, from the image already built."""

    def __init__(self, network: str) -> None:
        self._network = network

    @contextmanager
    def open_key_pair(self) -> Generator[KeyPair]:
        """Generate a key pair for this session."""
        with tempfile.TemporaryDirectory(prefix="nbkp-test-ssh-") as directory:
            yield generate_ssh_keypair(Path(directory))

    @contextmanager
    def open_storage(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Start a storage container."""
        key = key_pair[1].read_text().strip()
        # The rule nbkp tells users to install, so the tests check that it is enough.
        rules = generate_polkit_rules(
            {
                "testuser": [
                    UdisksFeature.FIXED_PATH,
                    UdisksFeature.ENCRYPTION,
                    UdisksFeature.DISK_IMAGE,
                ],
            },
        )
        with _open_container(
            lambda name: start_storage_container(name, self._network, key, rules),
        ) as (name, port):
            container = dockerlib.from_env().containers.get(name)
            script = (_SHARED / "breakable-volume.sh").read_text()
            write_in_container(container, "/breakable-volume.sh", script, mode="755")
            yield _wait_for_endpoint("test-server", port, key_pair)

    @contextmanager
    def open_bastion(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Start a bastion container."""
        key = key_pair[1].read_text().strip()
        with _open_container(
            lambda name: start_bastion_container(name, self._network, key),
        ) as (_, port):
            yield _wait_for_endpoint("bastion", port, key_pair)

    def run_pytest_beside_volumes(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run pytest in a container of its own (:mod:`.local_volumes_container`)."""
        return run_pytest_in_container(*args)


@contextmanager
def _open_container(start: Callable[[str], int]) -> Generator[tuple[str, int]]:
    """Run *start* with a name of its own, and remove the container even if it fails."""
    name = f"nbkp-test-{uuid.uuid4().hex[:12]}"
    try:
        yield name, start(name)
    finally:
        remove_container(name)


def _wait_for_endpoint(slug: str, port: int, key_pair: KeyPair) -> SshEndpoint:
    endpoint = create_test_ssh_endpoint(slug, "127.0.0.1", port, key_pair[0])
    wait_for_ssh(endpoint, timeout_seconds=30)
    return endpoint


RUNTIME = Runtime(
    open_hosts=open_docker_systemd_hosts,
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
