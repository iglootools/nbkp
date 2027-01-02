"""Docker helpers for the developer test CLI seed command."""

import contextlib
import functools
import os
import socket
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import docker as dockerlib
import docker.errors as docker_errors
from docker.models.containers import Container
lazy from cryptography.hazmat.primitives import serialization
lazy from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nbkp.config import SshConnectionOptions, SshEndpoint
from nbkp.remote.fabricssh import run_remote_command
from nbkp.remote.testkit.constants import (
    DETACH_DRIVES,
    DOCKER_DIR,
    FORGEJO_PORT,
    NETWORK_NAME,
)
from nbkp.remote.testkit.errors import (
    DockerError,
    DockerErrorKind,
    SentinelCreationError,
    SshNotReadyError,
)

IMAGE_TAG = "nbkp-demo-server:latest"

_TMPFS = ("/run", "/tmp", "/dev/shm")  # noqa: S108 -- the container's own

DEVICE_LINKS_TMPFS = {"/dev/disk": "dev", "/dev/mapper": "dev"}
"""
The folders of ``/dev`` that each container has to itself, though it shares the rest.

They hold the names that udev gives to devices. A container ignores the devices of the
others, so in a shared folder, nobody would remove the names of one that stopped. They
would then lead to whatever device next gets the same number.
"""

_WAIT_FOR_BOOT = """
timeout 30 sh -c 'until [ -S /run/systemd/private ]; do sleep 0.1; done'
timeout 60 systemctl is-system-running --wait || { systemctl --failed; exit 1; }
"""

SSH_PORT = "22/tcp"
WEB_PORT = f"{FORGEJO_PORT}/tcp"
_LOOPBACK = "127.0.0.1"
"""The address that the containers publish their ports on.

The storage container is privileged with the host's /dev mounted, and the demo and the
tests connect through loopback anyway, so nothing on the LAN should reach it."""


def free_ports_on_loopback(*container_ports: str) -> dict[str, tuple[str, int]]:
    """
    Return where to publish each of *container_ports*: on loopback, on a free port.

    Docker Desktop does not know which ports the programs of the Mac use. Left to pick
    one, it may take one of those, and run the container with nothing published.
    """
    with contextlib.ExitStack() as sockets:
        # All open at once, so that no two get the same port.
        return {
            port: sockets.enter_context(
                socket.create_server((_LOOPBACK, 0)),
            ).getsockname()
            for port in container_ports
        }


def _as_docker_error[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Raise a Docker SDK failure of *fn* as a :class:`DockerError`."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return fn(*args, **kwargs)
        except docker_errors.DockerException as exc:
            raise DockerError(DockerErrorKind.REQUEST_FAILED, str(exc)) from exc

    return wrapper


@dataclass(frozen=True)
class LuksMetadata:
    """
    Whether the test container set up its LUKS volume, and the volume's UUID.

    *uuid* is ``None`` when LUKS is not *available*.
    """

    available: bool
    uuid: str | None = None


def create_test_ssh_endpoint(
    slug: str,
    host: str,
    port: int,
    private_key: Path,
    *,
    proxy_jump: str | None = None,
) -> SshEndpoint:
    """
    Build an SSH endpoint for a test container.

    All test containers use ``testuser``, disabled host-key checking, and ``/dev/null``
    as the known-hosts file.
    """
    return SshEndpoint(
        slug=slug,
        host=host,
        port=port,
        user="testuser",
        key=str(private_key),
        proxy_jump=proxy_jump,
        connection_options=SshConnectionOptions(
            strict_host_key_checking=False,
            known_hosts_file="/dev/null",
        ),
    )


def check_docker() -> None:
    """Raise :class:`DockerError` (``UNAVAILABLE``) unless the Docker daemon answers."""
    try:
        client = dockerlib.from_env()
        client.ping()
    except docker_errors.DockerException as exc:
        raise DockerError(DockerErrorKind.UNAVAILABLE, str(exc)) from exc


SEED_SSH_DIR = "ssh"
"""The directory under a seed dir that holds the demo key pair."""


def generate_ssh_keypair(
    seed_dir: Path,
) -> tuple[Path, Path]:
    """
    Generate an SSH key pair readable by its owner alone.

    The key logs into a privileged container with the host's /dev, and the seed dir may
    be a predictable path under /tmp, so the key is never readable by other users, not
    even until a chmod.
    """
    ssh_dir = seed_dir / SEED_SSH_DIR
    ssh_dir.mkdir(mode=0o700)
    private_key_path = ssh_dir / "id_ed25519"
    public_key_path = ssh_dir / "id_ed25519.pub"

    key = Ed25519PrivateKey.generate()
    fd = os.open(private_key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.OpenSSH,
                serialization.NoEncryption(),
            ),
        )
    pub_bytes = key.public_key().public_bytes(
        serialization.Encoding.OpenSSH,
        serialization.PublicFormat.OpenSSH,
    )
    public_key_path.write_text(f"{pub_bytes.decode()} nbkp-demo\n", encoding="utf-8")

    return private_key_path, public_key_path


@_as_docker_error
def create_docker_network(name: str = NETWORK_NAME) -> str:
    """Recreate the network, force-disconnecting containers left on the old one."""
    client = dockerlib.from_env()
    try:
        old = client.networks.get(name)
        old.reload()
        for cid in list(old.attrs.get("Containers") or {}):
            # The container may have left the network on its own meanwhile.
            with contextlib.suppress(docker_errors.NotFound):
                old.disconnect(cid, force=True)
        old.remove()
    except docker_errors.NotFound:
        pass
    client.networks.create(name, driver="bridge")
    return name


@_as_docker_error
def remove_docker_network(name: str) -> None:
    """Remove the network *name*, if there is one. Nothing may be on it."""
    with contextlib.suppress(docker_errors.NotFound):
        dockerlib.from_env().networks.get(name).remove()


@_as_docker_error
def build_docker_image() -> None:
    """
    Build the demo server image from ``dockerbuild``, without the build cache.

    Raises :class:`DockerError` (``IMAGE_BUILD_FAILED``) when the build fails.
    """
    client = dockerlib.from_env()
    try:
        client.images.build(
            path=str(DOCKER_DIR),
            tag=IMAGE_TAG,
            nocache=True,
            # The SDK keeps the container of each build step otherwise.
            rm=True,
        )
    except docker_errors.BuildError as exc:
        raise DockerError(DockerErrorKind.IMAGE_BUILD_FAILED, str(exc)) from exc


def _run_storage_container(image: str, name: str | None = None) -> Container:
    """Boot a container that runs systemd, for :func:`_provision_storage_container`."""
    container = dockerlib.from_env().containers.run(
        image,
        detach=True,
        name=name,
        privileged=True,
        cgroupns="private",
        # What systemd expects to find mounted, and a /dev/shm apart from the host's.
        # When testuser logs out, logind deletes its shared memory there, which would
        # be that of the other containers' PostgreSQL too.
        tmpfs={**dict.fromkeys(_TMPFS, ""), **DEVICE_LINKS_TMPFS},
        # In a /dev of its own, an unlocked device has no node.
        volumes={"/dev": {"bind": "/dev", "mode": "rw"}},
        ports=free_ports_on_loopback(SSH_PORT, WEB_PORT),
    )
    # docker leaves run() unannotated; retire the cast when it annotates it.
    return cast("Container", container)


def _provision_storage_container(
    container: Container,
    authorized_key: str,
    polkit_rules: str,
    *,
    drives: bool = True,
) -> None:
    """
    Wait for the container to boot, then set up its user, volumes and drives.

    *authorized_key* is the public key ``testuser`` accepts, and *polkit_rules* what
    nbkp tells users to install. Without *drives* there is no volume for nbkp to mount,
    the encrypted one included.

    Raises :class:`DockerError` (``PROVISIONING_FAILED``) with what a script printed.
    """
    _run_in_container(container, ["bash", "-ec", _WAIT_FOR_BOOT])
    _run_in_container(
        container,
        ["bash", "/provision-storage-host.sh", authorized_key],
        environment={
            "NBKP_PACKAGES": "installed",
            "NBKP_DRIVES": "yes" if drives else "no",
            # By its hostname, the container knows its own: see own-device.sh.
            "NBKP_IMAGES": f"/var/lib/nbkp-test/{container.short_id}",
            # Containers share the kernel's device-mapper names.
            "NBKP_MAPPER": f"nbkp-{uuid.uuid4().hex[:12]}",
        },
    )
    write_in_container(container, "/etc/polkit-1/rules.d/50-nbkp.rules", polkit_rules)


def _run_in_container(
    container: Container,
    command: list[str],
    *,
    environment: dict[str, str] | None = None,
) -> None:
    """Run *command* as root, raising :class:`DockerError` when it fails."""
    done = container.exec_run(command, environment=environment)
    if done.exit_code != 0:
        output = done.output.decode(errors="replace").strip()
        raise DockerError(DockerErrorKind.PROVISIONING_FAILED, output[-4000:])


def write_in_container(
    container: Container,
    path: str,
    content: str,
    mode: str = "644",
) -> None:
    """Write *content* to a file of root's in *container*."""
    # Through the environment, since the SDK's exec takes no input.
    script = 'printf %s "$CONTENT" >"$2" && chmod "$1" "$2"'
    _run_in_container(
        container,
        ["bash", "-ec", script, "bash", mode, path],
        environment={"CONTENT": content},
    )


@_as_docker_error
def start_storage_container(
    name: str,
    network_name: str,
    authorized_key: str,
    polkit_rules: str,
    *,
    drives: bool = True,
) -> int:
    """
    Replace any container named *name*; return the host port mapped to its SSH.

    It is ``backup-server`` on the network. The image must already be built, with
    :func:`build_docker_image`.
    """
    remove_container(name)
    container = _run_storage_container(IMAGE_TAG, name)
    network = dockerlib.from_env().networks.get(network_name)
    network.connect(container, aliases=["backup-server"])
    _provision_storage_container(container, authorized_key, polkit_rules, drives=drives)
    return _ssh_port_of(container)


@_as_docker_error
def start_unprivileged_storage_container(
    name: str,
    network_name: str,
    authorized_key: str,
) -> int:
    """
    Do as :func:`start_storage_container`, in a container without special rights.

    It can mount nothing, so it has folders alone: no drive, and no volume on btrfs.
    """
    remove_container(name)
    client = dockerlib.from_env()
    container = client.containers.run(
        IMAGE_TAG,
        command=["bash", "/unprivileged-storage.sh", authorized_key],
        detach=True,
        name=name,
        ports=free_ports_on_loopback(SSH_PORT, WEB_PORT),
    )
    client.networks.get(network_name).connect(container, aliases=["backup-server"])
    return _ssh_port_of(container)


@_as_docker_error
def start_bastion_container(name: str, network_name: str, authorized_key: str) -> int:
    """
    Replace any container named *name*; return the host port mapped to its SSH.

    It runs sshd alone, as a jump proxy, from the image of the storage container.
    """
    remove_container(name)
    client = dockerlib.from_env()
    container = client.containers.run(
        IMAGE_TAG,
        command=["bash", "/bastion.sh", authorized_key],
        detach=True,
        name=name,
        ports=free_ports_on_loopback(SSH_PORT),
    )
    client.networks.get(network_name).connect(container)
    return _ssh_port_of(container)


def remove_container(name: str) -> None:
    """Remove the container *name*, if there is one, and release its drives."""
    with contextlib.suppress(docker_errors.NotFound):
        container = dockerlib.from_env().containers.get(name)
        # Docker refuses this when the container does not run.
        with contextlib.suppress(docker_errors.APIError):
            container.exec_run(DETACH_DRIVES)
        container.remove(force=True, v=True)


def _ssh_port_of(container: Container) -> int:
    """Return the host port mapped to the container's SSH."""
    container.reload()
    return int(container.ports[SSH_PORT][0]["HostPort"])


@_as_docker_error
def forgejo_url(storage: SshEndpoint) -> str:
    """Return where this computer reaches the Forgejo of the container *storage*."""
    for container in dockerlib.from_env().containers.list(ignore_removed=True):
        published = {
            port: int(bindings[0]["HostPort"])
            for port, bindings in container.ports.items()
            if bindings
        }
        if published.get(SSH_PORT) == storage.port and WEB_PORT in published:
            return f"http://127.0.0.1:{published[WEB_PORT]}"
    raise DockerError(
        DockerErrorKind.REQUEST_FAILED,
        f"no container publishes SSH on port {storage.port} and Forgejo",
    )


def wait_for_ssh(
    server: SshEndpoint,
    timeout_seconds: int = 30,
) -> None:
    """Poll SSH until the daemon sends its banner."""
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        try:
            with socket.create_connection(
                (server.host, server.port),
                timeout=2,
            ) as sock:
                data = sock.recv(256)
                if data.startswith(b"SSH-"):
                    return
        except OSError:
            pass
        time.sleep(1)
    raise SshNotReadyError(timeout_seconds)


def ssh_run(
    server: SshEndpoint,
    command: list[str],
    *,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """
    Run *command* on *server*, each element one argument.

    A path or a value in it is never parsed by the remote shell.
    """
    result = run_remote_command(server, command)
    if check and result.returncode != 0:
        error = subprocess.CalledProcessError(
            result.returncode,
            command,
            result.stdout,
            result.stderr,
        )
        # Its own message has neither.
        error.add_note(f"{result.stdout}{result.stderr}".strip())
        raise error
    return result


def ssh_exec(
    server: SshEndpoint,
    command: str,
    *,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """
    Run a fixed shell script on *server*.

    :func:`ssh_run` takes anything built from a path or a value.
    """
    return ssh_run(server, ["sh", "-c", command], check=check)


def create_sentinels(
    server: SshEndpoint,
    path: str,
    sentinels: list[str],
) -> None:
    """
    Create an empty file named after each of *sentinels* in *path* on *server*.

    Raises :class:`SentinelCreationError` at the first one that fails.
    """
    for sentinel_name in sentinels:
        result = ssh_run(server, ["touch", f"{path}/{sentinel_name}"], check=False)
        if result.returncode != 0:
            raise SentinelCreationError(sentinel_name, result.stderr)


# Tests drive LUKS through the production lifecycle functions
# (``mount_volume`` / ``umount_volume``), which delegate to udisks
# (``udisksctl``) authorized by the installed polkit rule.  Only
# ``read_luks_metadata`` remains here as infrastructure for fixture setup.


def read_luks_metadata(server: SshEndpoint) -> LuksMetadata:
    """
    Read the LUKS metadata of the test container.

    Returns ``LuksMetadata(available=False)`` if LUKS was not set up (e.g. dm-crypt
    kernel module unavailable on the Docker host).
    """
    available_result = ssh_exec(
        server,
        "cat /srv/luks-available 2>/dev/null || echo 0",
        check=False,
    )
    if available_result.stdout.strip() != "1":
        return LuksMetadata(available=False)
    else:
        uuid_result = ssh_exec(server, "cat /srv/luks-uuid")
        return LuksMetadata(
            available=True,
            uuid=uuid_result.stdout.strip(),
        )
