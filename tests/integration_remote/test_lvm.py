"""
Integration tests: LVM logical volumes in a disk image, encrypted or not.

The images are made with the storage host, as only root can create logical volumes. One
of the two volumes is a thin one, whose pool LVM shows as several devices.
"""

import uuid
from collections.abc import Generator
from dataclasses import dataclass

import pytest

from nbkp.config import (
    Config,
    LuksEncryptionConfig,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
    UmountPolicy,
    VeraCryptEncryptionConfig,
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

_UUID = "6c766d00-0000-4000-8000-000000000001"


@dataclass(frozen=True)
class _Kind:
    """One of the images of set-up-lvm.sh."""

    name: str
    encryption: LuksEncryptionConfig | VeraCryptEncryptionConfig | None = None
    device_uuid: str | None = None

    @property
    def image(self) -> str:
        return f"/srv/lvm-{self.name}.img"

    @property
    def group(self) -> str:
        return f"nbkp-test_{self.name}"


_LUKS = _Kind("luks", LuksEncryptionConfig(passphrase_id="lvm"), _UUID)
_VERACRYPT = _Kind("veracrypt", VeraCryptEncryptionConfig(passphrase_id="lvm"))
_PLAIN = _Kind("plain")

type _State = tuple[bool | None, bool | None, bool | None]


def _states(config: Config) -> tuple[_State, _State]:
    """Return what the volumes of *config* are when closed, and when mounted."""
    mounts = (volume.mount for volume in config.volumes.values())
    encrypted = any(
        isinstance(mount, UdisksMountConfig) and mount.encryption for mount in mounts
    )
    return (
        ((False, False, False), (True, True, True))
        if encrypted
        else ((False, None, False), (True, None, True))
    )


def _passphrase(_id: str) -> str:
    return LUKS_PASSPHRASE


def _config(
    endpoint: SshEndpoint,
    names: tuple[str, ...] = ("my-docs", "photos"),
    umount: UmountPolicy = UmountPolicy.RESTORE,
    kind: _Kind = _LUKS,
) -> Config:
    return Config(
        ssh_endpoints={endpoint.slug: endpoint},
        volumes={
            name: RemoteVolume(
                slug=name,
                ssh_endpoint=endpoint.slug,
                mount=UdisksMountConfig(
                    device_uuid=kind.device_uuid,
                    image=kind.image,
                    encryption=kind.encryption,
                    logical_volume=f"{kind.group}/{name}",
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
        assert set(_state(config).values()) == {_states(config)[1]}
        paths = {volume.path for volume in mounted.volumes.values()}
        assert len(paths) == len(config.volumes)
        for path in paths:
            ssh_exec(endpoint, f"echo kept > '{path}/file' && cat '{path}/file'")
    for end in ends:
        assert end.success, umount_failure_detail(end)
    return ends


@pytest.fixture(
    params=[
        pytest.param(_LUKS, id="luks"),
        pytest.param(
            _VERACRYPT,
            id="veracrypt",
            marks=pytest.mark.needs(Capability.REMOTE_VERACRYPT),
        ),
        pytest.param(_PLAIN, id="plain"),
    ],
)
def config(
    storage_endpoint: SshEndpoint,
    request: pytest.FixtureRequest,
) -> Generator[Config]:
    config = _config(storage_endpoint, kind=request.param)
    yield config
    umount_volumes(config, resolve_all_endpoints(config))
    assert set(_state(config).values()) == {_states(config)[0]}


def test_both_volumes_are_mounted_and_all_is_left_closed(
    storage_endpoint: SshEndpoint,
    config: Config,
) -> None:
    photos, docs = _back_up(storage_endpoint, config)

    assert photos.kept in {KeepReason.CONTAINER_IN_USE, KeepReason.IMAGE_IN_USE}
    assert docs.kept is None
    assert set(_state(config).values()) == {_states(config)[0]}
    left = ssh_run(storage_endpoint, ["lsblk", "-lno", "NAME"]).stdout
    assert "nbkp--test" not in left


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
    assert _state(config) == {
        "my-docs": (True, True, False),
        "photos": _states(config)[1],
    }
    [end] = umount_volumes(config, resolved, names=["photos"])
    assert end.kept is None, umount_failure_detail(end)
    assert set(_state(config).values()) == {_states(config)[0]}


def test_the_polkit_rule_does_not_allow_deleting_a_volume(
    storage_endpoint: SshEndpoint,
) -> None:
    """Udisks has one permission for all of LVM, which the rule has to narrow."""
    config = _config(storage_endpoint)
    [*call, _, signature, count, option, kind, value] = build_deactivate_command(
        LogicalVolumeDevice(_LUKS.group, "my-docs"),
    )
    with managed_mount(config, resolve_all_endpoints(config), _passphrase):
        result = ssh_run(
            storage_endpoint,
            [*call, "Delete", signature, count, option, kind, value],
            check=False,
        )
    assert result.returncode != 0
    assert "Not authorized" in result.stderr


def test_an_inactive_volume_is_activated(storage_endpoint: SshEndpoint) -> None:
    config = _config(storage_endpoint)
    ssh_run(
        storage_endpoint,
        ["udisksctl", "loop-setup", "--file", _LUKS.image, "--no-user-interaction"],
    )
    ssh_exec(
        storage_endpoint,
        f"udevadm settle && printf {LUKS_PASSPHRASE} | udisksctl unlock"
        f" -b /dev/disk/by-uuid/{_UUID} --key-file /dev/stdin --no-user-interaction",
    )
    ssh_run(storage_endpoint, build_enable_lvm_command())
    # Until the host has activated it, and udisks knows it.
    deactivate = build_deactivate_command(LogicalVolumeDevice(_LUKS.group, "my-docs"))
    ssh_exec(
        storage_endpoint,
        "for _ in $(seq 40); do"
        " [ -e /dev/mapper/nbkp--test_luks-my--docs ]"
        f" && {' '.join(f"'{part}'" for part in deactivate)} && exit 0;"
        " sleep 0.25; done; exit 1",
    )

    ends = _back_up(storage_endpoint, config)

    assert {end.kept for end in ends} == {KeepReason.FOUND_UNLOCKED}
    assert set(_state(config).values()) == {(True, True, False)}
    umount_volumes(config, resolve_all_endpoints(config))
    assert set(_state(config).values()) == {_states(config)[0]}


def test_a_volume_that_does_not_exist(storage_endpoint: SshEndpoint) -> None:
    wrong = f"no-{uuid.uuid4().hex[:8]}"
    config = _config(storage_endpoint, (wrong,))
    [result] = mount_volumes(config, resolve_all_endpoints(config), _passphrase)

    assert result.failure_reason is MountFailureKind.LOGICAL_VOLUME_NOT_FOUND
    assert result.failure is not None
    assert f"{_LUKS.group}/my-docs" in (result.failure.logical_volumes or ())
    [end] = umount_volumes(config, resolve_all_endpoints(config))
    assert end.success, umount_failure_detail(end)
    assert _state(config) == {wrong: _states(config)[0]}
