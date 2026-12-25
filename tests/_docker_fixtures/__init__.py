"""
Shared Docker test fixtures for e2e and integration tests.

Tests share a single session-scoped container and unlock/mount/lock the same
encrypted volume repeatedly.  This is reliable without any between-test reset
because the container shares the host ``/dev`` and ``/run/udev`` (see
``storage_container_spec``) — udev keeps the dm-crypt device state in sync,
so a fresh unlock always succeeds after a prior test's lock.
"""

import contextlib
import fcntl
import os
import shlex
import shutil
import sys
import tempfile
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import cast

import docker as dockerlib
import docker.errors as docker_errors
import pytest
from docker.models.containers import Container
from docker.models.networks import Network

# Deferred: every test run loads these fixtures as a plugin, and only the Docker
# suites start containers.
lazy from testcontainers.core.container import DockerContainer
lazy from testcontainers.core.wait_strategies import LogMessageWaitStrategy

from nbkp.config import (
    Config,
    LocalVolume,
    LuksEncryptionConfig,
    MountConfig,
    RemoteVolume,
    RsyncSyncConfig,
    SshEndpoint,
)
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.pool import connection_scope
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import (
    LUKS_PASSPHRASE,
    REMOTE_BACKUP_PATH,
    REMOTE_BTRFS_ENCRYPTED_PATH,
    REMOTE_BTRFS_PATH,
    REMOTE_MULTI_DEVICE_PATH,
    REMOTE_UNENCRYPTED_PATH,
    REMOTE_XFS_NO_REFLINK_PATH,
    REMOTE_XFS_PATH,
)
from nbkp.remote.testkit.docker import (
    DOCKER_DIR,
    SSH_PORT,
    SSH_PORT_ON_LOOPBACK,
    ContainerSpec,
    LuksMetadata,
    bastion_container_spec,
    check_docker,
    create_sentinels as create_sentinels,
    create_test_ssh_endpoint,
    generate_ssh_keypair,
    read_luks_metadata,
    ssh_exec,
    ssh_run,
    storage_container_spec,
    wait_for_ssh,
)
from tests.docker_images import provide_image


def assert_sentinels_after_sync(
    sync: RsyncSyncConfig,
    config: Config,
    ssh_endpoint: SshEndpoint,
    *,
    dest_suffix: str | None = None,
) -> None:
    """
    Assert sentinel files are handled correctly after sync.

    - .nbkp-src must NOT exist at the rsync destination
    - .nbkp-vol must NOT exist at the rsync destination
      (when it differs from the volume root)
    - .nbkp-dst must still exist at the destination
      sync endpoint path
    """
    dst_ep = config.destination_endpoint(sync)
    dst_vol = config.volumes[dst_ep.volume]
    vol_path = dst_vol.path
    subdir = dst_ep.subdir

    if dest_suffix is not None:
        if subdir is not None:
            rsync_target = f"{vol_path}/{subdir}/{dest_suffix}"
        else:
            rsync_target = f"{vol_path}/{dest_suffix}"
    elif subdir is not None:
        rsync_target = f"{vol_path}/{subdir}"
    else:
        rsync_target = vol_path

    sentinel_dir = f"{vol_path}/{subdir}" if subdir is not None else vol_path

    def _remote_exists(path: str) -> bool:
        r = ssh_run(ssh_endpoint, ["test", "-f", path], check=False)
        return r.returncode == 0

    def _check_exists(path: str) -> bool:
        match dst_vol:
            case LocalVolume():
                return Path(path).exists()
            case RemoteVolume():
                return _remote_exists(path)

    assert not _check_exists(f"{rsync_target}/.nbkp-src"), (
        f".nbkp-src was copied to rsync target {rsync_target}"
    )

    if rsync_target != vol_path:
        assert not _check_exists(f"{rsync_target}/.nbkp-vol"), (
            f".nbkp-vol found at rsync target {rsync_target}"
        )

    assert _check_exists(f"{sentinel_dir}/.nbkp-dst"), (
        f".nbkp-dst missing from {sentinel_dir}"
    )


def resolved_endpoints_for(
    server: SshEndpoint,
    volume: RemoteVolume,
) -> ResolvedEndpoints:
    """Build minimal ``ResolvedEndpoints`` for a single remote volume."""
    config = Config(
        ssh_endpoints={"test-server": server},
        volumes={volume.slug: volume},
    )
    return resolve_all_endpoints(config)


@pytest.fixture(scope="session")
def ssh_key_pair() -> Generator[tuple[Path, Path]]:
    """Generate an ephemeral ed25519 SSH key pair for tests."""
    tmpdir = Path(tempfile.mkdtemp(prefix="nbkp-test-ssh-"))
    pair = generate_ssh_keypair(tmpdir)

    yield pair

    shutil.rmtree(tmpdir, ignore_errors=True)


_TEST_IMAGE_TAG = "nbkp-test-server:latest"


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


@pytest.fixture(scope="session")
def docker_image(tmp_path_factory: pytest.TempPathFactory, worker_id: str) -> str:
    # Every container fixture starts from this image, so this is where a Docker
    # test first needs the daemon. Without one it fails, never skips: the Docker
    # suites run through their own mise tasks, where a skip would pass a run
    # that tested nothing. Probing here, not at import, also spares the unit
    # suite, which loads this plugin too, a ping of the daemon.
    check_docker()
    _set_docker_socket_for_cleanup()
    # xdist instantiates session fixtures once per worker, and concurrent builds
    # of one tag race inside the Docker daemon ("already exists, but accessing it
    # also failed"). So the first worker builds, under a lock, and the others wait
    # for it. The basetemp's parent is shared by the workers of one run only, so
    # every run still rebuilds and picks up Dockerfile changes.
    if worker_id == "master":
        provide_image(_TEST_IMAGE_TAG, DOCKER_DIR)
    else:
        shared = tmp_path_factory.getbasetemp().parent
        built = shared / "docker-image.built"
        with (shared / "docker-image.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not built.exists():
                provide_image(_TEST_IMAGE_TAG, DOCKER_DIR)
                built.touch()
    return _TEST_IMAGE_TAG


@pytest.fixture(scope="session")
def docker_network() -> Generator[Network]:
    """Create a Docker bridge network for inter-container comms."""
    client = dockerlib.from_env()
    name = f"nbkp-test-{uuid.uuid4().hex[:8]}"
    network = client.networks.create(name, driver="bridge")

    # docker leaves create() unannotated; retire the cast when it annotates it.
    yield cast("Network", network)

    with contextlib.suppress(docker_errors.APIError):
        network.remove()


@pytest.fixture(scope="session")
def luks_mapper_name() -> str:
    """
    Per-worker-unique LUKS device-mapper name.

    Privileged containers share the host VM kernel's device-mapper
    namespace, so a fixed ``/dev/mapper/<name>`` collides across the
    concurrent containers that pytest-xdist spins up (one per worker):
    a ``cryptsetup open`` in one worker's container fails with "Device
    <name> already exists", and a stale-cleanup ``cryptsetup close``
    in another would tear down a live mapper. A unique name per worker
    keeps each container's LUKS device independent. This is the single
    source of truth: it is passed to the container via env and used in
    every config and cleanup command that references the mapper.
    """
    return f"test-enc-{uuid.uuid4().hex[:12]}"


def _start_test_container(
    image: str,
    spec: ContainerSpec,
    network: Network,
    *,
    aliases: list[str] | None = None,
) -> DockerContainer:
    """Start a container from *spec* on *network*, once its sshd listens."""
    container = (
        DockerContainer(image)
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
    container.start()

    network.connect(container.get_wrapped_container(), aliases=aliases)
    return container


@pytest.fixture(scope="session")
def docker_container(
    ssh_key_pair: tuple[Path, Path],
    docker_image: str,
    docker_network: Network,
    luks_mapper_name: str,
) -> Generator[SshEndpoint]:
    """Start Docker container and yield SshEndpoint."""
    private_key, public_key = ssh_key_pair
    container = _start_test_container(
        docker_image,
        storage_container_spec(
            public_key.read_text(),
            luks_mapper_name=luks_mapper_name,
        ),
        docker_network,
        # The alias the bastion reaches it by.
        aliases=["backup-server"],
    )
    wrapped = container.get_wrapped_container()

    server = create_test_ssh_endpoint(
        "test-server",
        container.get_container_host_ip(),
        int(container.get_exposed_port(22)),
        private_key,
    )

    wait_for_ssh(server, timeout_seconds=30)

    yield server

    _detach_container_loop_devices(wrapped)
    container.stop()


def _detach_container_loop_devices(wrapped: Container) -> None:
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


@pytest.fixture(scope="session")
def bastion_container(
    ssh_key_pair: tuple[Path, Path],
    docker_image: str,
    docker_network: Network,
) -> Generator[SshEndpoint]:
    """Start a bastion (jump proxy) container."""
    private_key, public_key = ssh_key_pair
    container = _start_test_container(
        docker_image,
        bastion_container_spec(public_key.read_text()),
        docker_network,
    )

    server = create_test_ssh_endpoint(
        "bastion",
        container.get_container_host_ip(),
        int(container.get_exposed_port(22)),
        private_key,
    )

    wait_for_ssh(server, timeout_seconds=30)
    yield server

    container.stop()


@pytest.fixture(scope="session")
def proxied_ssh_endpoint(
    ssh_key_pair: tuple[Path, Path],
    bastion_container: SshEndpoint,  # noqa: ARG001 -- requested to start it (pytest)
    docker_container: SshEndpoint,  # noqa: ARG001 -- requested to start it (pytest)
) -> SshEndpoint:
    """SshEndpoint that routes through the bastion."""
    private_key, _ = ssh_key_pair
    return create_test_ssh_endpoint(
        "proxied-server",
        "backup-server",
        22,
        private_key,
        proxy_jump="bastion",
    )


@pytest.fixture(scope="session")
def docker_ssh_endpoint(
    docker_container: SshEndpoint,
) -> SshEndpoint:
    """SshEndpoint pointing at the Docker container."""
    return docker_container


@pytest.fixture(scope="session")
def docker_remote_volume() -> RemoteVolume:
    """RemoteVolume pointing at /srv/backups on the container."""
    return RemoteVolume(
        slug="test-remote",
        ssh_endpoint="test-server",
        path=REMOTE_BACKUP_PATH,
    )


@pytest.fixture(scope="session")
def remote_btrfs_volume() -> RemoteVolume:
    """RemoteVolume pointing at /srv/btrfs-backups."""
    return RemoteVolume(
        slug="test-btrfs",
        ssh_endpoint="test-server",
        path=REMOTE_BTRFS_PATH,
    )


@pytest.fixture(scope="session")
def remote_xfs_volume() -> RemoteVolume:
    """RemoteVolume pointing at an XFS filesystem with reflinks."""
    return RemoteVolume(
        slug="test-xfs",
        ssh_endpoint="test-server",
        path=REMOTE_XFS_PATH,
    )


@pytest.fixture(scope="session")
def remote_xfs_no_reflink_volume() -> RemoteVolume:
    """RemoteVolume pointing at an XFS filesystem formatted without reflinks."""
    return RemoteVolume(
        slug="test-xfs-no-reflink",
        ssh_endpoint="test-server",
        path=REMOTE_XFS_NO_REFLINK_PATH,
    )


@pytest.fixture(scope="session")
def remote_hardlink_volume() -> RemoteVolume:
    """RemoteVolume pointing at /srv/backups."""
    return RemoteVolume(
        slug="test-hl",
        ssh_endpoint="test-server",
        path=REMOTE_BACKUP_PATH,
    )


@pytest.fixture(scope="session")
def luks_metadata(docker_ssh_endpoint: SshEndpoint) -> LuksMetadata:
    """
    Lazily set up LUKS and read metadata from the Docker container.

    Triggers /setup-luks.sh on first use (idempotent), so tests that
    don't request this fixture skip the ~5-10s cryptsetup overhead.
    """
    result = ssh_exec(docker_ssh_endpoint, "sudo /setup-luks.sh", check=False)
    # Fails, never skips: a skip would pass a run that tested no encryption.
    assert result.returncode == 0, result.stderr
    return read_luks_metadata(docker_ssh_endpoint)


@pytest.fixture(scope="session")
def luks_uuid(luks_metadata: LuksMetadata) -> str:
    """UUID of the LUKS container."""
    assert luks_metadata.uuid is not None
    return luks_metadata.uuid


@pytest.fixture(scope="session")
def remote_encrypted_volume(luks_uuid: str) -> RemoteVolume:
    """
    RemoteVolume with MountConfig pointing at /srv/btrfs-encrypted-backups.

    The mount lifecycle is now driven by udisks2 (``udisksctl``); the
    container must run ``udisksd`` + polkit and carry an fstab entry that
    maps the cleartext device (``/dev/mapper/luks-<uuid>``) to this path.
    See the module docstring for the Docker-harness requirements that need
    real-Docker validation.
    """
    return RemoteVolume(
        slug="test-encrypted",
        ssh_endpoint="test-server",
        path=REMOTE_BTRFS_ENCRYPTED_PATH,
        mount=MountConfig(
            device_uuid=luks_uuid,
            encryption=LuksEncryptionConfig(
                passphrase_id="test-luks",
            ),
        ),
    )


def udisks_diagnostics(
    endpoint: SshEndpoint,
    volume: RemoteVolume,
    failure: object = None,
) -> str:
    """
    Return *failure* with what udev and udisks know of *volume*'s device.

    Pass it as a failed assertion's message, which pytest evaluates only when the
    assertion fails, so a passing run pays nothing. It tells apart the two ways
    udisks can lack an object for the by-uuid path nbkp unlocks: the device not
    enumerated yet (no object at all), or a re-probe after a lock that left its
    ``Symlinks`` without the by-uuid link. It also shows when the link itself is
    gone from ``/dev``, which detection then reports as a device not present.
    """
    if volume.mount is None:
        return f"{failure}\n(no udisks state: {volume.slug} has no mount config)"
    link = shlex.quote(f"/dev/disk/by-uuid/{volume.mount.device_uuid}")
    script = f"""
        date +%T.%N
        echo "$(ls /dev/disk/by-uuid | wc -l) links in /dev/disk/by-uuid"
        if [ -e {link} ]; then
            dev=$(readlink -f {link}); echo "{link} resolves to $dev"
        else
            echo "{link} does not exist"
            dev=$(udisksctl info -b {link} 2>/dev/null \
                | awk '$1 == "Device:" {{print $2}}')
            echo "udisks has it as ${{dev:-nothing}}"
        fi
        [ -n "$dev" ] && udevadm info --query=property --name="$dev" \
            | grep -E 'DEVLINKS|ID_FS_(TYPE|UUID)='
        echo '--- udisksctl info -b {link}'; udisksctl info -b {link}
        [ -n "$dev" ] && echo "--- udisksctl info -b $dev" \
            && udisksctl info -b "$dev" \
            | grep -E 'Device:|Symlinks|IdType|IdUUID|CleartextDevice'
        losetup -l | grep -E '^NAME|encrypted'; ls -l /dev/mapper/
        pgrep -a udisksd || echo 'udisksd is not running'
    """
    state = ssh_exec(endpoint, script, check=False)
    return f"{failure}\n--- udisks state ---\n{state.stdout}{state.stderr}"


@pytest.fixture(scope="session")
def unencrypted_uuid(
    luks_metadata: LuksMetadata,  # noqa: ARG001 -- requested to set the volume up (pytest)
    docker_ssh_endpoint: SshEndpoint,
) -> str:
    """Filesystem UUID of the plain ext4 volume that ``setup-luks.sh`` creates too."""
    return _read_volume_uuid(docker_ssh_endpoint, "unencrypted")


def _read_volume_uuid(endpoint: SshEndpoint, name: str) -> str:
    """Read the UUID ``setup-luks.sh`` saved for volume *name*."""
    return ssh_run(endpoint, ["cat", f"/srv/{name}-uuid"]).stdout.strip()


@pytest.fixture(scope="session")
def remote_unencrypted_volume(unencrypted_uuid: str) -> RemoteVolume:
    """
    RemoteVolume with a mount-managed, genuinely unencrypted ext4 device.

    ``device_uuid`` is the filesystem UUID; nbkp mounts it directly via
    ``udisksctl mount`` (no LUKS unlock), and the container's fstab maps that
    UUID to the fixed path.
    """
    return RemoteVolume(
        slug="test-unencrypted-mount",
        ssh_endpoint="test-server",
        path=REMOTE_UNENCRYPTED_PATH,
        mount=MountConfig(device_uuid=unencrypted_uuid),
    )


@pytest.fixture(scope="session")
def remote_multi_device_volume(
    luks_metadata: LuksMetadata,  # noqa: ARG001 -- requested to set the volume up (pytest)
    docker_ssh_endpoint: SshEndpoint,
) -> RemoteVolume:
    """RemoteVolume on an unencrypted btrfs filesystem that spans two devices."""
    uuid = _read_volume_uuid(docker_ssh_endpoint, "multi-device")
    return RemoteVolume(
        slug="test-multi-device",
        ssh_endpoint="test-server",
        path=REMOTE_MULTI_DEVICE_PATH,
        mount=MountConfig(device_uuid=uuid),
    )


def _build_cleanup_script(luks_mapper_name: str) -> str:
    """
    Build a single bash script that cleans all test artifacts.

    Batched into one SSH round-trip instead of N individual commands,
    which significantly reduces cleanup time per test. The LUKS mapper
    name is per-worker-unique (see the ``luks_mapper_name`` fixture), so
    it is threaded in rather than read from a shared constant.
    """
    return f"""\
#!/bin/bash
set -e

clean_btrfs_base() {{
    local base="$1"
    if [ -d "$base/snapshots" ]; then
        for snap in "$base"/snapshots/*/; do
            [ -d "$snap" ] || continue
            btrfs property set "$snap" ro false 2>/dev/null || true
            btrfs subvolume delete "$snap" 2>/dev/null || true
        done
    fi
    btrfs subvolume delete "$base/staging" 2>/dev/null || true
    # A plain directory, for reflink snapshots.
    rm -rf "$base/staging" 2>/dev/null || true
    rm -f "$base/latest" 2>/dev/null || true
    rm -rf "$base/snapshots" 2>/dev/null || true
}}

rm -rf {REMOTE_BACKUP_PATH}/*
find {REMOTE_BACKUP_PATH} -name '.nbkp-*' -delete 2>/dev/null || true

for xfs in {REMOTE_XFS_PATH} {REMOTE_XFS_NO_REFLINK_PATH}; do
    find "$xfs" -mindepth 1 -delete 2>/dev/null || true
done

clean_btrfs_base {REMOTE_BTRFS_PATH}
clean_btrfs_base {REMOTE_BTRFS_PATH}/snapshots
rm -rf {REMOTE_BTRFS_PATH}/bare 2>/dev/null || true
find {REMOTE_BTRFS_PATH} -name '.nbkp-*' -delete 2>/dev/null || true

if [ -f /srv/luks-uuid ]; then
    LUKS_UUID=$(cat /srv/luks-uuid)
    if [ -n "$LUKS_UUID" ]; then
        echo -n '{LUKS_PASSPHRASE}' | sudo cryptsetup open \
            --type luks "/dev/disk/by-uuid/$LUKS_UUID" \
            {luks_mapper_name} - 2>/dev/null || true
        sudo mount -o user_subvol_rm_allowed \
            /dev/mapper/{luks_mapper_name} {REMOTE_BTRFS_ENCRYPTED_PATH} \
            2>/dev/null || true

        clean_btrfs_base {REMOTE_BTRFS_ENCRYPTED_PATH}/snapshots
        btrfs subvolume delete {REMOTE_BTRFS_ENCRYPTED_PATH}/snapshots \
            2>/dev/null || true
        rm -rf {REMOTE_BTRFS_ENCRYPTED_PATH}/bare 2>/dev/null || true
        find {REMOTE_BTRFS_ENCRYPTED_PATH} -name '.nbkp-*' -delete 2>/dev/null || true

        sudo umount {REMOTE_BTRFS_ENCRYPTED_PATH} 2>/dev/null || true
        sudo cryptsetup close {luks_mapper_name} 2>/dev/null || true
    fi
fi
"""


@pytest.fixture(autouse=True)
def reuse_connections(request: pytest.FixtureRequest) -> Generator[None]:
    """
    Keep SSH connections open for the length of a test, as a CLI command does.

    Without it, each remote command opens its own, which took 40% of the suite's time.
    """
    if "docker_ssh_endpoint" in request.fixturenames:
        with connection_scope():
            yield
    else:
        yield


@pytest.fixture(autouse=True)
def cleanup_remote(
    request: pytest.FixtureRequest,
    reuse_connections: None,  # noqa: ARG001 -- the cleanup uses the test's connection (pytest)
) -> Generator[None]:
    """
    Clean up the storage container's volumes between tests.

    All cleanup runs in a single SSH round-trip for performance.
    """
    yield

    if "docker_ssh_endpoint" not in request.fixturenames:
        return

    server = cast("SshEndpoint", request.getfixturevalue("docker_ssh_endpoint"))
    # luks_mapper_name is a cheap session-scoped string; requesting it
    # never triggers container/LUKS setup, so it is safe to resolve here.
    mapper = str(request.getfixturevalue("luks_mapper_name"))
    ssh_exec(server, _build_cleanup_script(mapper), check=False)
