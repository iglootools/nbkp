"""
Integration tests: volumes on the partitions of one drive, or of one disk image.

The drive is the image too, but attached by the test, as if it had been plugged in.
"""

import time
import uuid
from collections.abc import Generator
from dataclasses import dataclass, replace

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    LuksEncryptionConfig,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
    UmountPolicy,
    Volume,
    VolumeSlug,
)
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.output import mount_failure_detail, umount_failure_detail
from nbkp.disks.session import managed_mount
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.restore import KeepReason
from nbkp.mountengine.results import MountFailureKind, UmountResult
from nbkp.mountengine.udisks.image import attach_image
from nbkp.remote.dispatch import run_on_volume
from nbkp.remote.resolution import resolve_all_endpoints
from tests._storage_fixtures import (
    LUKS_PASSPHRASE,
    ssh_exec,
    ssh_run,
    udisks_diagnostics,
)

# A plain filesystem, then a copy of the LUKS container of the encrypted image. Both are
# written in the file: a user cannot write to a partition.
_PARTITION_SCRIPT = """\
set -e
truncate -s 64M "$1"
printf '%s\\n' 2048,32768 34816,65536 | /usr/sbin/sfdisk --quiet --label "$2" "$1"
truncate -s 16M "$1.plain"
/usr/sbin/mkfs.ext4 -q -E root_owner=$(id -u):$(id -g) "$1.plain"
/usr/sbin/blkid -s UUID -o value "$1.plain"
dd if="$1.plain" of="$1" bs=512 seek=2048 conv=notrunc status=none
dd if=/srv/encrypted-image.img of="$1" bs=512 seek=34816 conv=notrunc status=none
rm "$1.plain"
cat /srv/encrypted-image-uuid
"""

type _State = tuple[bool | None, bool | None, bool | None]

_CLOSED: dict[str, _State] = {
    "plain": (False, None, False),
    "secret": (False, False, False),
}
_OPEN: dict[str, _State] = {"plain": (True, None, True), "secret": (True, True, True)}


@dataclass(frozen=True)
class _Drive:
    """An image with a volume on each of its two partitions."""

    endpoint: SshEndpoint
    path: str
    plain_uuid: str
    luks_uuid: str

    def config(
        self,
        *,
        in_image: bool = True,
        umount: UmountPolicy = UmountPolicy.RESTORE,
    ) -> Config:
        image = self.path if in_image else None
        mounts = {
            "plain": UdisksMountConfig(
                device_uuid=self.plain_uuid,
                image=image,
                umount=umount,
            ),
            "secret": UdisksMountConfig(
                device_uuid=self.luks_uuid,
                image=image,
                encryption=LuksEncryptionConfig(passphrase_id="secret"),
                umount=umount,
            ),
        }
        return Config(
            ssh_endpoints={self.endpoint.slug: self.endpoint},
            volumes={
                slug: RemoteVolume(
                    slug=slug,
                    ssh_endpoint=self.endpoint.slug,
                    mount=mount,
                )
                for slug, mount in mounts.items()
            },
        )


def _passphrase(_id: str) -> SecretStr:
    return SecretStr(LUKS_PASSPHRASE)


def _state(config: Config) -> dict[str, _State]:
    """Return whether each volume is attached, unlocked and mounted."""

    def state_of(volume: Volume) -> _State:
        assert volume.mount is not None
        caps = check_mount_status(volume, volume.mount, resolve_all_endpoints(config))
        return caps.attached, caps.unlocked, caps.mounted

    return {slug: state_of(volume) for slug, volume in config.volumes.items()}


def _back_up(drive: _Drive, config: Config) -> list[UmountResult]:
    """Write to each volume of *config* while nbkp has it mounted."""
    ends: list[UmountResult] = []
    with managed_mount(
        config,
        resolve_all_endpoints(config),
        _passphrase,
        on_umount_end=lambda _, result: ends.append(result),
    ) as (mounted, _):
        paths = {slug: volume.path for slug, volume in mounted.volumes.items()}
        volume = config.volumes[VolumeSlug("secret")]
        assert isinstance(volume, RemoteVolume)
        assert None not in paths.values(), udisks_diagnostics(drive.endpoint, volume)
        assert len(set(paths.values())) == len(paths)
        for path in paths.values():
            ssh_exec(drive.endpoint, f"echo kept > '{path}/file' && cat '{path}/file'")
    return ends


@pytest.fixture(params=["gpt", "dos"])
def drive(
    request: pytest.FixtureRequest,
    storage_endpoint: SshEndpoint,
    image_prefix: str,
) -> Generator[_Drive]:
    path = f"{image_prefix}drive {uuid.uuid4().hex}.img"
    made = ssh_run(
        storage_endpoint,
        ["sh", "-c", _PARTITION_SCRIPT, "sh", path, request.param],
    )
    plain_uuid, luks_uuid = made.stdout.split()
    drive = _Drive(storage_endpoint, path, plain_uuid, luks_uuid)
    yield drive
    config = drive.config()
    umount_volumes(config, resolve_all_endpoints(config))
    ssh_run(storage_endpoint, ["rm", path])


class TestImage:
    def test_both_volumes_are_mounted_and_the_image_left_detached(
        self,
        drive: _Drive,
    ) -> None:
        config = drive.config()
        assert _state(config) == _CLOSED

        secret, plain = _back_up(drive, config)

        assert secret.success, umount_failure_detail(secret)
        assert secret.kept is KeepReason.IMAGE_IN_USE
        assert plain.success, umount_failure_detail(plain)
        assert plain.kept is None
        assert _state(config) == _CLOSED

    def test_unmounting_one_leaves_the_other(self, drive: _Drive) -> None:
        config = drive.config(umount=UmountPolicy.ALWAYS)
        resolved = resolve_all_endpoints(config)
        for result in mount_volumes(config, resolved, _passphrase):
            assert result.success, mount_failure_detail(result)
        assert _state(config) == _OPEN

        [end] = umount_volumes(config, resolved, names=[VolumeSlug("plain")])

        assert end.kept is KeepReason.IMAGE_IN_USE, umount_failure_detail(end)
        assert _state(config) == {**_OPEN, "plain": (True, None, False)}
        [end] = umount_volumes(config, resolved, names=[VolumeSlug("secret")])
        assert end.kept is None, umount_failure_detail(end)
        assert _state(config) == _CLOSED

    def test_a_uuid_that_no_partition_has(self, drive: _Drive) -> None:
        wrong = replace(drive, plain_uuid=str(uuid.uuid4())).config()
        resolved = resolve_all_endpoints(wrong)
        with managed_mount(
            wrong,
            resolved,
            _passphrase,
            names=[VolumeSlug("plain")],
        ) as (_, seen):
            reason = seen[VolumeSlug("plain")].mount_failure_reason
        assert reason is MountFailureKind.IMAGE_MISMATCH
        assert _state(drive.config()) == _CLOSED


def test_both_volumes_of_a_drive_are_left_locked(drive: _Drive) -> None:
    volume = drive.config().volumes[VolumeSlug("plain")]
    attached = attach_image(
        volume,
        drive.path,
        resolve_all_endpoints(drive.config()),
        run=run_on_volume,
        sleep=time.sleep,
    )
    assert attached.returncode == 0, attached.stderr
    # As one drive with two partitions: neither volume says that it is in an image.
    config = drive.config(in_image=False)

    for end in _back_up(drive, config):
        assert end.success, umount_failure_detail(end)

    assert _state(config) == {
        "plain": (None, None, False),
        "secret": (None, False, False),
    }
