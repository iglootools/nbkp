"""
Fixtures the integration and end-to-end tests share, whatever runtime they run on.

`NBKP_TEST_RUNTIME` selects who provides the storage host and the bastion; see
tests/_runtimes/.
"""

import shlex
from collections.abc import Generator
from pathlib import Path
from typing import cast

import pytest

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
    REMOTE_MULTI_DEVICE_PATH,
    REMOTE_UNENCRYPTED_PATH,
)
from nbkp.remote.testkit.docker import (
    LUKS_PASSPHRASE as LUKS_PASSPHRASE,
    REMOTE_BACKUP_PATH,
    REMOTE_BTRFS_ENCRYPTED_PATH,
    REMOTE_BTRFS_PATH,
    REMOTE_XFS_NO_REFLINK_PATH,
    REMOTE_XFS_PATH,
    LuksMetadata,
    create_sentinels as create_sentinels,
    create_test_ssh_endpoint,
    read_luks_metadata,
    ssh_exec,
    ssh_run,
)
from tests._runtimes import KeyPair, RuntimeKind, StorageHosts, selected_runtime
from tests._runtimes.capabilities import skip_what_is_not_provided
from tests._runtimes.docker_nosystemd import open_docker_nosystemd_hosts
from tests._runtimes.docker_systemd import open_docker_systemd_hosts
from tests._runtimes.machine import MachineHosts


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


def pytest_configure() -> None:
    """Refuse an unknown runtime once, not in every test that needs its hosts."""
    selected_runtime()


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Run each test where the runtime provides what it needs."""
    skip_what_is_not_provided(items, selected_runtime())


@pytest.fixture(scope="session")
def storage_hosts(
    tmp_path_factory: pytest.TempPathFactory,
    worker_id: str,
) -> Generator[StorageHosts]:
    """Provide the hosts of the runtime `NBKP_TEST_RUNTIME` selects."""
    # The parent is shared by the workers of one run only, so every run rebuilds the
    # image and picks up Dockerfile changes.
    shared_dir = tmp_path_factory.getbasetemp().parent
    match selected_runtime():
        case RuntimeKind.DOCKER_SYSTEMD:
            with open_docker_systemd_hosts(shared_dir, worker_id) as systemd:
                yield systemd
        case RuntimeKind.DOCKER_NOSYSTEMD:
            with open_docker_nosystemd_hosts(shared_dir, worker_id) as nosystemd:
                yield nosystemd
        case RuntimeKind.MACHINE:
            yield MachineHosts(worker_id)


@pytest.fixture(scope="session")
def ssh_key_pair(storage_hosts: StorageHosts) -> Generator[KeyPair]:
    """Provide the SSH key pair the tests log in with."""
    with storage_hosts.open_key_pair() as key_pair:
        yield key_pair


@pytest.fixture(scope="session")
def docker_container(
    storage_hosts: StorageHosts,
    ssh_key_pair: KeyPair,
) -> Generator[SshEndpoint]:
    """Provide the storage host."""
    with storage_hosts.open_storage(ssh_key_pair) as endpoint:
        yield endpoint


@pytest.fixture(scope="session")
def bastion_container(
    storage_hosts: StorageHosts,
    ssh_key_pair: KeyPair,
) -> Generator[SshEndpoint]:
    """Provide the bastion (jump proxy)."""
    with storage_hosts.open_bastion(ssh_key_pair) as endpoint:
        yield endpoint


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
def luks_metadata(
    storage_hosts: StorageHosts,
    docker_ssh_endpoint: SshEndpoint,
) -> LuksMetadata:
    """Have the runtime set up the disks nbkp mounts, and read the LUKS metadata."""
    storage_hosts.prepare_disks(docker_ssh_endpoint)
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


# One script, so that cleaning up takes one SSH round trip per test.
_CLEANUP_SCRIPT = f"""\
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
    """Clean up the storage host's volumes between tests."""
    yield

    if "docker_ssh_endpoint" not in request.fixturenames:
        return

    server = cast("SshEndpoint", request.getfixturevalue("docker_ssh_endpoint"))
    ssh_exec(server, _CLEANUP_SCRIPT, check=False)
