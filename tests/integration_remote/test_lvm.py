"""
Integration tests: LVM logical volumes in one LUKS container, itself a disk image.

The image is made with the storage host, as only root can create logical volumes. One of
the two is a thin volume, whose pool LVM shows as several devices.
"""

import uuid
from collections.abc import Generator

import pytest

from nbkp.config import (
    Config,
    LuksEncryptionConfig,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
    UmountPolicy,
    Volume,
)
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.output import mount_failure_detail, umount_failure_detail
from nbkp.disks.plan import MountAction, plan_lifecycle
from nbkp.disks.session import managed_mount
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.restore import KeepReason
from nbkp.mountengine.results import MountFailureKind, UmountResult
from nbkp.mountengine.udisks.commands import (
    build_deactivate_command,
    build_enable_lvm_command,
)
from nbkp.mountengine.udisks.device import LogicalVolumeDevice
from nbkp.remote.resolution import resolve_all_endpoints
from tests._runtimes import Capability
from tests._storage_fixtures import LUKS_PASSPHRASE, ssh_exec, ssh_run

pytestmark = pytest.mark.needs(Capability.REMOTE_LVM)

# As set-up-lvm.sh makes it.
_IMAGE = "/srv/lvm-image.img"
_UUID = "6c766d00-0000-4000-8000-000000000001"
_GROUP = "nbkp-test_vg"

type _State = tuple[bool | None, bool | None, bool | None]
_CLOSED: _State = (False, False, False)
_OPEN: _State = (True, True, True)


def _passphrase(_id: str) -> str:
    return LUKS_PASSPHRASE


def _config(
    endpoint: SshEndpoint,
    names: tuple[str, ...] = ("my-docs", "photos"),
    umount: UmountPolicy = UmountPolicy.RESTORE,
) -> Config:
    return Config(
        ssh_endpoints={endpoint.slug: endpoint},
        volumes={
            name: RemoteVolume(
                slug=name,
                ssh_endpoint=endpoint.slug,
                mount=UdisksMountConfig(
                    device_uuid=_UUID,
                    image=_IMAGE,
                    encryption=LuksEncryptionConfig(passphrase_id="lvm"),
                    logical_volume=f"{_GROUP}/{name}",
                    umount=umount,
                ),
            )
            for name in names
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
        assert set(_state(config).values()) == {_OPEN}
        paths = {volume.path for volume in mounted.volumes.values()}
        assert len(paths) == len(config.volumes)
        for path in paths:
            ssh_exec(endpoint, f"echo kept > '{path}/file' && cat '{path}/file'")
    for end in ends:
        assert end.success, umount_failure_detail(end)
    return ends


@pytest.fixture
def config(storage_endpoint: SshEndpoint) -> Generator[Config]:
    config = _config(storage_endpoint)
    yield config
    umount_volumes(config, resolve_all_endpoints(config))
    assert set(_state(config).values()) == {_CLOSED}


def test_both_volumes_are_mounted_and_the_container_left_locked(
    storage_endpoint: SshEndpoint,
    config: Config,
) -> None:
    photos, docs = _back_up(storage_endpoint, config)

    assert photos.kept is KeepReason.CONTAINER_IN_USE
    assert docs.kept is None
    assert set(_state(config).values()) == {_CLOSED}
    left = ssh_run(storage_endpoint, ["lsblk", "-lno", "NAME"]).stdout
    assert "nbkp--test_vg" not in left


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

    [end] = umount_volumes(config, resolved, names=["my-docs"])

    assert end.kept is KeepReason.CONTAINER_IN_USE, umount_failure_detail(end)
    assert _state(config) == {"my-docs": (True, True, False), "photos": _OPEN}
    [end] = umount_volumes(config, resolved, names=["photos"])
    assert end.kept is None, umount_failure_detail(end)
    assert set(_state(config).values()) == {_CLOSED}


def test_the_polkit_rule_does_not_allow_deleting_a_volume(
    storage_endpoint: SshEndpoint,
    config: Config,
) -> None:
    """Udisks has one permission for all of LVM, which the rule has to narrow."""
    [*call, _, signature, count, option, kind, value] = build_deactivate_command(
        LogicalVolumeDevice(_GROUP, "my-docs"),
    )
    with managed_mount(config, resolve_all_endpoints(config), _passphrase):
        result = ssh_run(
            storage_endpoint,
            [*call, "Delete", signature, count, option, kind, value],
            check=False,
        )
    assert result.returncode != 0
    assert "Not authorized" in result.stderr


def test_an_inactive_volume_is_activated(
    storage_endpoint: SshEndpoint,
    config: Config,
) -> None:
    ssh_run(
        storage_endpoint,
        ["udisksctl", "loop-setup", "--file", _IMAGE, "--no-user-interaction"],
    )
    ssh_exec(
        storage_endpoint,
        f"udevadm settle && printf {LUKS_PASSPHRASE} | udisksctl unlock"
        f" -b /dev/disk/by-uuid/{_UUID} --key-file /dev/stdin --no-user-interaction",
    )
    ssh_run(storage_endpoint, build_enable_lvm_command())
    # Until the host has activated it, and udisks knows it.
    deactivate = build_deactivate_command(LogicalVolumeDevice(_GROUP, "my-docs"))
    ssh_exec(
        storage_endpoint,
        "for _ in $(seq 40); do"
        " [ -e /dev/mapper/nbkp--test_vg-my--docs ]"
        f" && {' '.join(f"'{part}'" for part in deactivate)} && exit 0;"
        " sleep 0.25; done; exit 1",
    )

    ends = _back_up(storage_endpoint, config)

    assert {end.kept for end in ends} == {KeepReason.FOUND_UNLOCKED}
    assert set(_state(config).values()) == {(True, True, False)}


def test_a_volume_that_does_not_exist(storage_endpoint: SshEndpoint) -> None:
    wrong = f"no-{uuid.uuid4().hex[:8]}"
    config = _config(storage_endpoint, (wrong,))
    [result] = mount_volumes(config, resolve_all_endpoints(config), _passphrase)

    assert result.failure_reason is MountFailureKind.LOGICAL_VOLUME_NOT_FOUND
    assert result.failure is not None
    assert f"{_GROUP}/my-docs" in (result.failure.logical_volumes or ())
    [end] = umount_volumes(config, resolve_all_endpoints(config))
    assert end.success, umount_failure_detail(end)
    assert _state(config) == {wrong: _CLOSED}
