"""
Integration tests: a drive pulled out with an image without a UUID on it attached.

That is LVM, or a VeraCrypt volume, right in the image. One with a UUID is in
test_disk_images.py.
"""

import shlex
from collections.abc import Generator
from dataclasses import dataclass

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
)
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.output import umount_failure_detail
from nbkp.disks.session import managed_mount
from nbkp.mountengine.results import (
    MountFailureKind,
    MountResult,
    UmountFailureKind,
    UmountResult,
)
from nbkp.mountengine.udisks.detection import find_left_over
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.throwaway import attach_disk, run_as_root
from tests._runtimes import Capability
from tests._storage_fixtures import ssh_exec, ssh_run
from tests._storage_fixtures.pulled_drive import PULLED_DRIVE, pull_out

pytestmark = pytest.mark.needs(
    Capability.THROWAWAY_DISKS,
    Capability.REMOTE_LVM,
    Capability.REMOTE_VERACRYPT,
)

_PASSWORD = "correct horse battery staple"


def _passphrase(_id: str) -> SecretStr:
    return SecretStr(_PASSWORD)


def _mount(config: Config) -> list[MountResult]:
    return mount_volumes(config, resolve_all_endpoints(config), _passphrase)


def _umount(config: Config) -> list[UmountResult]:
    return umount_volumes(config, resolve_all_endpoints(config))


@dataclass(frozen=True)
class _Drive:
    """The drive, mounted, and a volume in an image on it."""

    endpoint: SshEndpoint
    config: Config
    """With the drive alone."""
    folder: str
    """Where it is mounted."""

    def pull_out(self) -> None:
        pull_out(self.endpoint, self.folder)

    def plug_in(self) -> None:
        attach_disk(self.endpoint, PULLED_DRIVE)
        [mounted] = _mount(self.config)
        assert mounted.effective_path == self.folder

    def with_volume(self, mount: UdisksMountConfig, path: str | None = None) -> Config:
        """Return a config with the volume in the image alone."""
        docs = RemoteVolume(
            slug="docs",
            ssh_endpoint=self.endpoint.slug,
            path=path,
            mount=mount,
        )
        return self.config.model_copy(update={"volumes": {docs.slug: docs}})

    def make_udisks_forget(self) -> None:
        """Have the kernel report a change, after which udisks reads the path again."""
        script = "udevadm trigger --settle --action=change --subsystem-match=block"
        run_as_root(self.endpoint, script).check_returncode()

    def loops(self, image: str) -> list[str]:
        """Return the paths of the files that are attached from a drive."""
        files = ssh_exec(
            self.endpoint,
            "cat /sys/block/loop*/loop/backing_file 2>/dev/null || true",
        ).stdout.splitlines()
        return [file for file in files if file.endswith(image.rpartition("/")[2])]


@pytest.fixture
def drive(
    pulled_drive: RemoteVolume,
    storage_endpoint: SshEndpoint,
) -> Generator[_Drive]:
    config = Config(
        ssh_endpoints={storage_endpoint.slug: storage_endpoint},
        volumes={pulled_drive.slug: pulled_drive},
    )
    [mounted] = _mount(config)
    assert mounted.effective_path is not None, mounted
    yield _Drive(storage_endpoint, config, mounted.effective_path)
    _umount(config)


@pytest.fixture
def lvm(drive: _Drive, image_prefix: str) -> UdisksMountConfig:
    image = f"{drive.folder}/{image_prefix.rpartition('/')[2]}lvm.img"
    copy = ["cp", "--sparse=always", "/srv/lvm-plain.img", image]
    ssh_run(drive.endpoint, copy)
    return UdisksMountConfig(image=image, logical_volume="nbkp-test_plain/my-docs")


@pytest.fixture
def veracrypt(drive: _Drive, image_prefix: str) -> UdisksMountConfig:
    image = f"{drive.folder}/{image_prefix.rpartition('/')[2]}vc.img"
    ssh_run(
        drive.endpoint,
        [
            *("veracrypt", "--text", "--non-interactive", "--create", image),
            *("--size=1M", "--quick", "--volume-type=normal", "--filesystem=FAT"),
            *("--encryption=AES", "--hash=SHA-512", "--pim=0", "--keyfiles="),
            *(f"--password={_PASSWORD}", "--random-source=/dev/urandom"),
        ],
    )
    return UdisksMountConfig(
        image=image,
        encryption=VeraCryptEncryptionConfig(passphrase_id="vc"),
    )


def test_a_run_closes_what_it_attached(
    drive: _Drive,
    veracrypt: UdisksMountConfig,
) -> None:
    config = drive.with_volume(veracrypt)
    ends: list[UmountResult] = []
    with managed_mount(
        config,
        resolve_all_endpoints(config),
        _passphrase,
        on_umount_end=lambda _, result: ends.append(result),
    ) as (_, seen):
        assert [o.mounted for o in seen.values()] == [True]
        drive.pull_out()
        drive.make_udisks_forget()
        assert drive.loops(veracrypt.image or "")
    [end] = ends
    assert end.success, umount_failure_detail(end)
    assert drive.loops(veracrypt.image or "") == []


@pytest.mark.parametrize("plugged_in_again", [False, True])
def test_a_veracrypt_volume_without_a_path_is_closed_later(
    plugged_in_again: bool,  # noqa: FBT001 -- parametrized
    drive: _Drive,
    veracrypt: UdisksMountConfig,
) -> None:
    config = drive.with_volume(veracrypt)
    [opened] = _mount(config)
    assert opened.success, opened

    drive.pull_out()
    if plugged_in_again:
        drive.plug_in()
        [refused] = _mount(config)
        assert refused.failure_reason is MountFailureKind.IMAGE_LEFT_OPEN

    [end] = _umount(config)
    assert end.success, umount_failure_detail(end)
    assert drive.loops(veracrypt.image or "") == []


def test_a_veracrypt_volume_mounted_at_its_path_is_closed_later(
    drive: _Drive,
    veracrypt: UdisksMountConfig,
) -> None:
    config = drive.with_volume(veracrypt)
    [opened] = _mount(config)
    assert opened.success, opened
    declared = drive.with_volume(veracrypt, opened.effective_path)

    drive.pull_out()
    drive.make_udisks_forget()

    [end] = _umount(declared)
    assert end.success, umount_failure_detail(end)
    assert drive.loops(veracrypt.image or "") == []


def test_a_veracrypt_volume_that_nothing_tells_is_closed_by_hand(
    drive: _Drive,
    veracrypt: UdisksMountConfig,
) -> None:
    config = drive.with_volume(veracrypt)
    [opened] = _mount(config)
    assert opened.success, opened

    drive.pull_out()
    drive.make_udisks_forget()

    [volume] = config.volumes.values()
    left = find_left_over(volume, veracrypt, resolve_all_endpoints(config))
    assert left is not None
    try:
        [end] = _umount(config)
        assert end.failure_reason is UmountFailureKind.IMAGE_LEFT_OPEN
        assert left.device in (umount_failure_detail(end) or "")
        assert drive.loops(veracrypt.image or "")
    finally:
        # Each as nbkp prints it.
        for command in left.closing_commands:
            ssh_exec(drive.endpoint, shlex.join(command))
    assert drive.loops(veracrypt.image or "") == []


@pytest.mark.parametrize("plugged_in_again", [False, True])
def test_lvm_is_closed_later(
    plugged_in_again: bool,  # noqa: FBT001 -- parametrized
    drive: _Drive,
    lvm: UdisksMountConfig,
) -> None:
    config = drive.with_volume(lvm)
    [opened] = _mount(config)
    assert opened.success, opened

    drive.pull_out()
    drive.make_udisks_forget()
    if plugged_in_again:
        drive.plug_in()

    try:
        [refused] = _mount(config)
        assert refused.failure_reason is (
            MountFailureKind.IMAGE_LEFT_OPEN
            if plugged_in_again
            else MountFailureKind.DEVICE_NOT_PRESENT
        )
        assert len(drive.loops(lvm.image or "")) == 1
    finally:
        [end] = _umount(config)
    assert end.success, umount_failure_detail(end)
    assert drive.loops(lvm.image or "") == []
    if plugged_in_again:
        [reopened] = _mount(config)
        assert reopened.success, reopened
        for end in _umount(config):
            assert end.success, umount_failure_detail(end)
