"""
The docker-systemd runtime: a container per worker that boots systemd.

The container is provisioned by the script that provisions the machine
runtime, and starts its services itself. What is left to work around is what containers
share: the kernel's loop devices and device-mapper names, and `/dev`.
"""

import subprocess
import tempfile
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import cast

import docker as dockerlib
from docker.models.containers import Container

from nbkp.config import SshEndpoint
from nbkp.disks.auth import generate_polkit_rules
from nbkp.remote.testkit.docker import (
    DOCKER_DIR,
    SSH_PORT,
    SSH_PORT_ON_LOOPBACK,
    check_docker,
    create_test_ssh_endpoint,
    generate_ssh_keypair,
    wait_for_ssh,
)
from tests._runtimes import KeyPair
from tests._runtimes.docker_on_host import run_pytest_in_container
from tests.docker_images import provide_image_once

_HERE = Path(__file__).resolve().parent
_IMAGE_TAG = "nbkp-test-systemd:latest"

_TMPFS = ("/run", "/tmp", "/dev/shm")  # noqa: S108 -- the container's own

_WAIT_FOR_BOOT = """
timeout 30 sh -c 'until [ -S /run/systemd/private ]; do sleep 0.1; done'
timeout 60 systemctl is-system-running --wait || { systemctl --failed; exit 1; }
"""

# A loop device outlives its container, and the pool is the kernel's. Matched by backing
# file, so that only this container's are detached.
_DETACH_LOOPS = """
for image in /var/lib/nbkp-test/*.img; do
    for device in $(losetup --noheadings --output NAME --associated "$image"); do
        losetup --detach "$device"
    done
done
"""


class ContainerSetupError(RuntimeError):
    """The container did not boot, or could not be provisioned."""


@contextmanager
def open_docker_systemd_hosts(
    shared_dir: Path,
    worker_id: str,
) -> Generator[DockerSystemdHosts]:
    """Boot and provision a container, for as long as the block."""
    check_docker()
    provide_image_once(shared_dir, worker_id, _IMAGE_TAG, _HERE / "docker-systemd")
    with (
        tempfile.TemporaryDirectory(prefix="nbkp-test-ssh-") as directory,
        _open_container() as container,
    ):
        key_pair = generate_ssh_keypair(Path(directory))
        _provision(container, key_pair[1].read_text().strip())
        container.reload()
        port = int(container.ports[SSH_PORT][0]["HostPort"])
        yield DockerSystemdHosts(port, key_pair)


class DockerSystemdHosts:
    """Serves one container, which is both the storage host and the bastion."""

    def __init__(self, port: int, key_pair: KeyPair) -> None:
        self._port = port
        self._key_pair = key_pair

    @contextmanager
    def open_key_pair(self) -> Generator[KeyPair]:
        """Provide the key the container was provisioned with."""
        yield self._key_pair

    @contextmanager
    def open_storage(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Provide the container."""
        yield self._endpoint("test-server", key_pair)

    @contextmanager
    def open_bastion(self, key_pair: KeyPair) -> Generator[SshEndpoint]:
        """Provide the container again, whose /etc/hosts names it `backup-server`."""
        yield self._endpoint("bastion", key_pair)

    def run_pytest_on_host(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run pytest in a container of its own (:mod:`.docker_on_host`)."""
        return run_pytest_in_container(*args)

    def prepare_disks(self, storage: SshEndpoint) -> None:
        """Do nothing: provisioning set the disks up."""

    def _endpoint(self, slug: str, key_pair: KeyPair) -> SshEndpoint:
        endpoint = create_test_ssh_endpoint(slug, "127.0.0.1", self._port, key_pair[0])
        wait_for_ssh(endpoint, timeout_seconds=30)
        return endpoint


@contextmanager
def _open_container() -> Generator[Container]:
    container = dockerlib.from_env().containers.run(
        _IMAGE_TAG,
        detach=True,
        privileged=True,
        cgroupns="private",
        # What systemd expects to find mounted, and a /dev/shm apart from the host's.
        # When testuser logs out, logind deletes its shared memory there, which would
        # be that of the other containers' PostgreSQL too.
        tmpfs=dict.fromkeys(_TMPFS, ""),
        # In a /dev of its own, an unlocked device has no node.
        volumes={"/dev": {"bind": "/dev", "mode": "rw"}},
        ports={SSH_PORT: SSH_PORT_ON_LOOPBACK},
    )
    try:
        # docker leaves run() unannotated; retire the cast when it annotates it.
        yield cast("Container", container)
    finally:
        container.exec_run(["bash", "-c", _DETACH_LOOPS])
        container.remove(force=True, v=True)


def _provision(container: Container, authorized_key: str) -> None:
    _run_in(container, "bash", "-ec", _WAIT_FOR_BOOT)
    # Device-mapper names are the kernel's too, so each worker needs its own.
    settings = ["NBKP_PACKAGES=installed", f"NBKP_MAPPER=nbkp-{uuid.uuid4().hex[:12]}"]
    script = (_HERE / "provision-systemd.sh").read_text()
    command = ["env", *settings, "bash", "-s", "--", authorized_key]
    _run_in(container, *command, stdin=script)
    breakable = (DOCKER_DIR / "breakable-volume.sh").read_text()
    install = ["install", "-m", "755", "/dev/stdin", "/breakable-volume.sh"]
    _run_in(container, *install, stdin=breakable)
    # The rule nbkp tells users to install, so the tests check that it is enough.
    rule = generate_polkit_rules("testuser")
    _run_in(container, "tee", "/etc/polkit-1/rules.d/50-nbkp.rules", stdin=rule)


def _run_in(container: Container, *command: str, stdin: str = "") -> None:
    # The docker command, since the SDK's exec takes no input.
    done = subprocess.run(
        ["docker", "exec", "-i", str(container.id), *command],
        input=stdin,
        capture_output=True,
        check=False,
        text=True,
    )
    if done.returncode != 0:
        raise ContainerSetupError(done.stdout[-2000:] + done.stderr[-2000:])
