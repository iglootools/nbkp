"""
Integration tests: partitions inside an encrypted volume.

They are made with ``disks create-script``, and used as disk images. The one with
sectors of 4096 bytes is used as a disk, as an image is attached with sectors of 512.
"""

import uuid
from collections.abc import Generator
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    LuksEncryptionConfig,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
    UmountPolicy,
    VeraCryptEncryptionConfig,
    Volume,
    VolumeSlug,
)
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.output import mount_failure_detail, umount_failure_detail
from nbkp.disks.plan import MountAction, plan_lifecycle
from nbkp.disks.session import managed_mount
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.restore import KeepReason
from nbkp.mountengine.results import MountFailureKind, UmountResult
from nbkp.mountengine.udisks.commands import UDISKS, UDISKS_PATH, object_name
from nbkp.remote.resolution import resolve_all_endpoints
from tests._runtimes import Capability
from tests._storage_fixtures import ssh_exec, ssh_run
from tests._storage_fixtures.drives import assert_all_match
from tests._storage_fixtures.layouts import (
    LUKS,
    PASSPHRASE,
    VERACRYPT,
    Mounts,
    created_disk,
    created_image,
    image_path,
)
from tests._storage_fixtures.waits import mount_impatiently

pytestmark = pytest.mark.needs(Capability.REMOTE_INNER_PARTITIONS)

_UUID = "70617274-0000-4000-8000-0000000000"


@dataclass(frozen=True)
class _Kind:
    """A disk whose encrypted partition has two partitions inside."""

    name: str
    number: str
    encryption: LuksEncryptionConfig | VeraCryptEncryptionConfig
    device_uuid: str | None = None
    partition_uuid: str | None = None
    encryption_label: str | None = None
    is_image: bool = True

    @property
    def disk(self) -> str:
        return f"partitions-{self.name}"

    def image(self, endpoint: SshEndpoint) -> str | None:
        """Return where the image is, when the disk is used as one."""
        return image_path(endpoint, self.disk) if self.is_image else None

    def volume_uuid(self, partition: str) -> str:
        return f"{_UUID}{self.number}{partition}"


# The unlocked device is named after the label, not after the UUID that the polkit rule
# has.
_LUKS = _Kind("luks", "1", LUKS, f"{_UUID}10", encryption_label="nbkp-labelled")
_LUKS_4K = _Kind("luks-4k", "2", LUKS, f"{_UUID}20", is_image=False)
_VERACRYPT = _Kind("veracrypt", "3", VERACRYPT, partition_uuid=str(uuid.uuid4()))


def _mounts(kind: _Kind) -> Mounts:
    """Return what to create on the disk of *kind*."""
    return {
        f"part-{partition}": {
            "device_uuid": kind.device_uuid,
            "partition_uuid": kind.partition_uuid,
            "encryption": kind.encryption,
            "volume_uuid": kind.volume_uuid(partition),
            "drive": {
                "filesystem": "ext4",
                "encryption_label": kind.encryption_label,
                **size,
            },
        }
        for partition, size in (("1", {"size": "40MiB"}), ("2", {}))
    }


def _created(endpoint: SshEndpoint, kind: _Kind) -> AbstractContextManager[str]:
    return (
        created_image(endpoint, kind.disk, _mounts(kind))
        if kind.is_image
        else created_disk(endpoint, kind.disk, _mounts(kind), sector_size=4096)
    )


@pytest.fixture(scope="module", autouse=True)
def _luks_image(storage_endpoint: SshEndpoint) -> Generator[None]:
    with _created(storage_endpoint, _LUKS):
        yield


type _State = tuple[bool | None, bool | None, bool | None]

_CLOSED: _State = (False, False, False)
_MOUNTED: _State = (True, True, True)


def _passphrase(_id: str) -> SecretStr:
    return SecretStr(PASSPHRASE)


def _config(
    endpoint: SshEndpoint,
    kind: _Kind = _LUKS,
    partitions: tuple[str, ...] = ("1", "2"),
    umount: UmountPolicy = UmountPolicy.RESTORE,
) -> Config:
    image = kind.image(endpoint)
    return Config(
        ssh_endpoints={endpoint.slug: endpoint},
        volumes={
            f"part-{partition}": RemoteVolume(
                slug=f"part-{partition}",
                ssh_endpoint=endpoint.slug,
                mount=UdisksMountConfig(
                    device_uuid=kind.device_uuid,
                    partition_uuid=kind.partition_uuid,
                    image=image,
                    encryption=kind.encryption,
                    volume_uuid=kind.volume_uuid(partition),
                    umount=umount,
                ),
            )
            for partition in partitions
        },
    )


def _state(config: Config) -> dict[str, _State]:
    """Return whether each volume is attached, unlocked and mounted."""

    def state_of(volume: Volume) -> _State:
        assert volume.mount is not None
        caps = check_mount_status(volume, volume.mount, resolve_all_endpoints(config))
        return caps.attached, caps.unlocked, caps.mounted

    return {slug: state_of(volume) for slug, volume in config.volumes.items()}


def _back_up(endpoint: SshEndpoint, config: Config) -> list[UmountResult]:
    """Write to each volume of *config* while nbkp has it mounted."""
    ends: list[UmountResult] = []
    with managed_mount(
        config,
        resolve_all_endpoints(config),
        _passphrase,
        on_umount_end=lambda _, result: ends.append(result),
    ) as (mounted, _):
        # A disk is not attached by nbkp, as an image is.
        states = {state[1:] for state in _state(config).values()}
        assert states == {_MOUNTED[1:]}
        paths = {volume.path for volume in mounted.volumes.values()}
        assert len(paths) == len(config.volumes)
        for path in paths:
            ssh_exec(endpoint, f"echo kept > '{path}/file' && cat '{path}/file'")
        assert_all_match(endpoint, config)
    for end in ends:
        assert end.success, umount_failure_detail(end)
    return ends


def _backing_files(endpoint: SshEndpoint) -> str:
    return ssh_run(endpoint, ["losetup", "--list", "--noheadings"]).stdout


@pytest.fixture(autouse=True)
def _all_closed(storage_endpoint: SshEndpoint) -> Generator[None]:
    yield
    config = _config(storage_endpoint)
    umount_volumes(config, resolve_all_endpoints(config))
    assert set(_state(config).values()) == {_CLOSED}


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param(_LUKS, id="luks"),
        pytest.param(_LUKS_4K, id="luks-4k"),
        pytest.param(
            _VERACRYPT,
            id="veracrypt",
            marks=pytest.mark.needs(Capability.REMOTE_VERACRYPT),
        ),
    ],
)
def test_both_partitions_are_mounted_and_all_is_left_closed(
    storage_endpoint: SshEndpoint,
    kind: _Kind,
) -> None:
    config = _config(storage_endpoint, kind)
    # The other tests use this one too.
    with nullcontext() if kind is _LUKS else _created(storage_endpoint, kind):
        kept, last = _back_up(storage_endpoint, config)

        assert kept.kept in {KeepReason.CONTAINER_IN_USE, KeepReason.IMAGE_IN_USE}
        assert last.kept is None
        closed = _CLOSED if kind.is_image else (None, False, False)
        assert set(_state(config).values()) == {closed}
        if (image := kind.image(storage_endpoint)) is not None:
            assert image not in _backing_files(storage_endpoint)


def test_unmounting_one_leaves_the_other(storage_endpoint: SshEndpoint) -> None:
    config = _config(storage_endpoint, umount=UmountPolicy.ALWAYS)
    resolved = resolve_all_endpoints(config)
    for result in mount_volumes(config, resolved, _passphrase):
        assert result.success, mount_failure_detail(result)
    plans = plan_lifecycle(config, resolved, mounting=False)
    assert [plan.actions for plan in plans] == [
        (MountAction.UNMOUNT,),
        (MountAction.UNMOUNT, MountAction.LOCK, MountAction.DETACH),
    ]

    [end] = umount_volumes(config, resolved, names=[VolumeSlug("part-1")])

    assert end.kept is KeepReason.CONTAINER_IN_USE, umount_failure_detail(end)
    assert _state(config) == {"part-1": (True, True, False), "part-2": _MOUNTED}
    [end] = umount_volumes(config, resolved, names=[VolumeSlug("part-2")])
    assert end.kept is None, umount_failure_detail(end)
    assert set(_state(config).values()) == {_CLOSED}


def test_a_container_found_unlocked_stays_so(storage_endpoint: SshEndpoint) -> None:
    config = _config(storage_endpoint)
    ssh_run(
        storage_endpoint,
        [
            "udisksctl",
            "loop-setup",
            "--file",
            str(_LUKS.image(storage_endpoint)),
            "--no-user-interaction",
        ],
    )
    ssh_exec(
        storage_endpoint,
        f"udevadm settle && printf '{PASSPHRASE}' | udisksctl unlock"
        f" -b /dev/disk/by-uuid/{_LUKS.device_uuid} --key-file /dev/stdin"
        " --no-user-interaction",
    )

    ends = _back_up(storage_endpoint, config)

    assert {end.kept for end in ends} == {KeepReason.FOUND_UNLOCKED}
    assert set(_state(config).values()) == {(True, True, False)}


def test_a_uuid_that_no_partition_has(storage_endpoint: SshEndpoint) -> None:
    config = _config(storage_endpoint, partitions=("9",))

    [slug] = config.volumes
    result = mount_impatiently(config, slug, _passphrase)

    assert result.failure_reason is MountFailureKind.PARTITION_NOT_FOUND
    [end] = umount_volumes(config, resolve_all_endpoints(config))
    assert end.success, umount_failure_detail(end)
    assert set(_state(config).values()) == {_CLOSED}


def test_the_polkit_rule_does_not_allow_opening_another_disk(
    storage_endpoint: SshEndpoint,
) -> None:
    """Udisks has one permission for all disks, which the rule has to narrow."""
    # By the name that the kernel has for it, as udisks does.
    disk = ssh_exec(
        storage_endpoint,
        'basename "$(readlink -f "$(findmnt --nofsroot -no SOURCE /)")"',
    ).stdout.strip()
    result = ssh_run(
        storage_endpoint,
        [
            *("busctl", "--system", "--allow-interactive-authorization=no", "call"),
            UDISKS,
            f"{UDISKS_PATH}/block_devices/{object_name(disk)}",
            f"{UDISKS}.Block",
            *("OpenDevice", "sa{sv}", "r", "0"),
        ],
        check=False,
    )
    assert result.returncode != 0
    assert "Not authorized" in result.stderr
