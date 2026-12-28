"""
Integration tests: a volume in a disk image, which nbkp attaches through udisks.

Each test has a copy of the image at a path of its own: containers share the kernel's
list of loop devices, where the images of others would have the same path.
"""

import time
import uuid
from collections.abc import Generator

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    DriveConfig,
    LuksEncryptionConfig,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
    UmountPolicy,
    VolumeSlug,
)
from nbkp.disks.check import DriveCheckKind
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.output import mount_failure_detail, umount_failure_detail
from nbkp.disks.session import managed_mount
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.comparison import CheckOutcome, DriveField
from nbkp.mountengine.restore import KeepReason
from nbkp.mountengine.results import MountFailureKind, UmountResult
from nbkp.mountengine.udisks.image import attach_image
from nbkp.remote.dispatch import run_on_volume
from tests._storage_fixtures import (
    LUKS_PASSPHRASE,
    resolved_endpoints_for,
    ssh_exec,
    ssh_run,
    udisks_diagnostics,
)
from tests._storage_fixtures.drives import assert_all_match, check_both_ways, outcomes

_HOME = "/home/testuser"
_BLKID = "/usr/sbin/blkid -s UUID -o value"


class _Host:
    """The storage host, with one volume in a disk image of its own."""

    def __init__(self, endpoint: SshEndpoint, volume: RemoteVolume) -> None:
        self.endpoint = endpoint
        self.volume = volume
        self.config = Config(
            ssh_endpoints={endpoint.slug: endpoint},
            volumes={volume.slug: volume},
        )
        self.resolved = resolved_endpoints_for(endpoint, volume)
        assert volume.mount is not None
        assert volume.mount.image is not None
        self.mount = volume.mount
        self.image = volume.mount.image

    def state(self) -> tuple[bool | None, bool | None, bool | None]:
        """Return whether the volume is attached, unlocked and mounted."""
        caps = check_mount_status(self.volume, self.mount, self.resolved)
        return caps.attached, caps.unlocked, caps.mounted

    def attach(self, image: str) -> None:
        result = attach_image(
            self.volume,
            image,
            self.resolved,
            run=run_on_volume,
            sleep=time.sleep,
        )
        assert result.returncode == 0, result.stderr

    def umount(self) -> UmountResult:
        [result] = umount_volumes(self.config, self.resolved)
        return result


def _passphrase(_id: str) -> SecretStr:
    return SecretStr(LUKS_PASSPHRASE)


def _volume(image: str, device_uuid: str, *, encrypted: bool) -> RemoteVolume:
    return RemoteVolume(
        slug="docs",
        ssh_endpoint="test-server",
        mount=UdisksMountConfig(
            device_uuid=device_uuid,
            image=image,
            encryption=(
                LuksEncryptionConfig(passphrase_id="docs") if encrypted else None
            ),
        ),
    )


@pytest.fixture
def image(storage_endpoint: SshEndpoint, image_prefix: str) -> Generator[str]:
    """Return the path of a copy of the encrypted image."""
    # A space, as nothing keeps a user from having one.
    path = f"{image_prefix}disk image {uuid.uuid4().hex}.img"
    ssh_run(storage_endpoint, ["cp", "/srv/encrypted-image.img", path])
    yield path
    ssh_run(storage_endpoint, ["rm", path])


@pytest.fixture
def encrypted(storage_endpoint: SshEndpoint, image: str) -> Generator[_Host]:
    result = ssh_run(storage_endpoint, ["cat", "/srv/encrypted-image-uuid"])
    volume = _volume(image, result.stdout.strip(), encrypted=True)
    host = _Host(storage_endpoint, volume)
    yield host
    host.umount()


@pytest.fixture
def unencrypted(storage_endpoint: SshEndpoint, image_prefix: str) -> Generator[_Host]:
    path = f"{image_prefix}plain-{uuid.uuid4().hex}.img"
    ssh_exec(
        storage_endpoint,
        f"truncate -s 16M {path} && /usr/sbin/mkfs.ext4 -q -E"
        f" root_owner=$(id -u):$(id -g) {path}",
    )
    fs_uuid = ssh_exec(storage_endpoint, f"{_BLKID} {path}").stdout.strip()
    host = _Host(storage_endpoint, _volume(path, fs_uuid, encrypted=False))
    yield host
    host.umount()
    ssh_run(storage_endpoint, ["rm", path])


def _write_and_read(host: _Host, config: Config) -> None:
    path = config.volumes[host.volume.slug].path
    assert path is not None, udisks_diagnostics(host.endpoint, host.volume)
    ssh_exec(host.endpoint, f"echo kept > '{path}/file'")
    assert ssh_run(host.endpoint, ["cat", f"{path}/file"]).stdout == "kept\n"
    assert_all_match(host.endpoint, config)


def test_an_image_that_is_not_what_the_config_says(unencrypted: _Host) -> None:
    said = {"filesystem": "btrfs", "size": "16MiB"}
    mount = unencrypted.mount.model_copy(
        update={"drive": DriveConfig.model_validate(said)},
    )
    volume = unencrypted.volume.model_copy(update={"mount": mount})
    host = _Host(unencrypted.endpoint, volume)
    assert check_both_ways(host.endpoint, host.config).kind is (
        DriveCheckKind.NOT_ATTACHED
    )

    with managed_mount(host.config, host.resolved, _passphrase):
        check = check_both_ways(host.endpoint, host.config)

    found = outcomes(check)
    assert found.pop(DriveField.FILESYSTEM) is CheckOutcome.MISMATCH
    assert set(found.values()) == {CheckOutcome.OK}


class TestLifecycle:
    def test_an_encrypted_image_is_left_detached(self, encrypted: _Host) -> None:
        assert encrypted.state() == (False, False, False)
        ends: list[UmountResult] = []
        with managed_mount(
            encrypted.config,
            encrypted.resolved,
            _passphrase,
            on_umount_end=lambda _, result: ends.append(result),
        ) as (config, _):
            assert encrypted.state() == (True, True, True)
            _write_and_read(encrypted, config)
        [end] = ends
        assert end.success, umount_failure_detail(end)
        assert encrypted.state() == (False, False, False)

    def test_an_unencrypted_image_is_left_detached(self, unencrypted: _Host) -> None:
        with managed_mount(
            unencrypted.config,
            unencrypted.resolved,
            _passphrase,
        ) as (config, _):
            assert unencrypted.state() == (True, None, True)
            _write_and_read(unencrypted, config)
        assert unencrypted.state() == (False, None, False)

    def test_an_image_found_attached_is_left_attached(self, encrypted: _Host) -> None:
        encrypted.attach(encrypted.image)
        ends: list[UmountResult] = []
        with managed_mount(
            encrypted.config,
            encrypted.resolved,
            _passphrase,
            on_umount_end=lambda _, result: ends.append(result),
        ):
            assert encrypted.state() == (True, True, True)
        assert [end.kept for end in ends] == [KeepReason.FOUND_ATTACHED]
        assert encrypted.state() == (True, False, False)

    def test_always_detaches_an_image_found_attached(self, encrypted: _Host) -> None:
        encrypted.attach(encrypted.image)
        with managed_mount(
            encrypted.config,
            encrypted.resolved,
            _passphrase,
            umount=UmountPolicy.ALWAYS,
        ):
            pass
        assert encrypted.state() == (False, False, False)

    def test_mounting_twice_attaches_once(self, encrypted: _Host) -> None:
        for _ in range(2):
            [result] = mount_volumes(
                encrypted.config,
                encrypted.resolved,
                _passphrase,
            )
            assert result.success, mount_failure_detail(result)
        files = ssh_exec(
            encrypted.endpoint,
            # Those of other containers can go away meanwhile.
            "cat /sys/block/loop*/loop/backing_file 2>/dev/null || true",
        ).stdout.splitlines()
        assert files.count(encrypted.image) == 1


class TestFailures:
    def test_a_wrong_passphrase_leaves_the_image_detached(
        self,
        encrypted: _Host,
    ) -> None:
        with managed_mount(
            encrypted.config,
            encrypted.resolved,
            lambda _: SecretStr("wrong"),
        ) as (_, observations):
            reason = observations[VolumeSlug("docs")].mount_failure_reason
            assert reason is MountFailureKind.UNLOCK_FAILED
        assert encrypted.state() == (False, False, False)

    def test_a_missing_image(self, storage_endpoint: SshEndpoint) -> None:
        missing = _volume(f"{_HOME}/none.img", str(uuid.uuid4()), encrypted=True)
        host = _Host(storage_endpoint, missing)
        [result] = mount_volumes(host.config, host.resolved, _passphrase)
        assert result.failure_reason is MountFailureKind.DEVICE_NOT_PRESENT
        assert result.failure is not None
        assert result.failure.image == host.image

    def test_a_uuid_the_image_does_not_hold(
        self,
        storage_endpoint: SshEndpoint,
        image: str,
    ) -> None:
        wrong = _volume(image, str(uuid.uuid4()), encrypted=True)
        host = _Host(storage_endpoint, wrong)
        with managed_mount(host.config, host.resolved, _passphrase) as (_, seen):
            reason = seen[VolumeSlug("docs")].mount_failure_reason
            assert reason is MountFailureKind.IMAGE_MISMATCH
            assert host.state()[0] is True
        assert host.state()[0] is False

    def test_a_copy_attached_first_is_not_mounted(self, encrypted: _Host) -> None:
        copy = f"{encrypted.image}.copy"
        ssh_run(encrypted.endpoint, ["cp", encrypted.image, copy])
        assert encrypted.mount.device_uuid is not None
        copied = _Host(
            encrypted.endpoint,
            _volume(copy, encrypted.mount.device_uuid, encrypted=True),
        )
        copied.attach(copy)
        try:
            [result] = mount_volumes(
                encrypted.config,
                encrypted.resolved,
                _passphrase,
            )
            assert result.failure_reason is MountFailureKind.IMAGE_MISMATCH
            assert result.failure is not None
            assert result.failure.other_device is not None
            assert encrypted.umount().success
            assert copied.state() == (True, False, False)
        finally:
            assert copied.umount().success
            ssh_run(encrypted.endpoint, ["rm", copy])
