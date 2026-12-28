"""
Integration tests: disks with several volumes, as ``disks create-script`` makes them.

Each volume is mounted, written to and checked, and nothing is left open afterwards.
"""

import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    EncryptionConfig,
    SshEndpoint,
)
from nbkp.disks.create import CreationKind, plan_creation
from nbkp.disks.output import mount_failure_detail
from nbkp.disks.session import managed_mount
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.throwaway import run_as_root, throwaway_disk
from tests._runtimes import Capability
from tests._storage_fixtures import ssh_exec, ssh_run
from tests._storage_fixtures.drives import assert_all_match
from tests._storage_fixtures.layouts import (
    LUKS,
    PASSPHRASE,
    VERACRYPT,
    Mounts,
    config_of,
    creation_script,
    run_creation,
)

pytestmark = pytest.mark.needs(Capability.THROWAWAY_DISKS)

_LVM_GROUP = "nbkp-layouts"


def _new() -> str:
    return str(uuid.uuid4())


def _side_by_side() -> Mounts:
    return {
        "plain": {
            "device_uuid": _new(),
            "drive": {"filesystem": "ext4", "size": "60MiB", "partition_label": "one"},
        },
        "shared": {
            "partition_uuid": _new(),
            "drive": {"filesystem": "exfat", "size": "70MiB"},
        },
        "secret": {
            "device_uuid": _new(),
            "encryption": LUKS,
            "drive": {"filesystem": "btrfs", "encryption_label": "secret"},
        },
    }


def _encrypted(encryption: EncryptionConfig) -> dict[str, Any]:
    """Return what finds an encrypted partition, which several volumes can be in."""
    key = "device_uuid" if encryption is LUKS else "partition_uuid"
    return {key: _new(), "encryption": encryption}


def _alone(encryption: EncryptionConfig) -> Mounts:
    return {"alone": {**_encrypted(encryption), "drive": {"filesystem": "ext4"}}}


def _logical_volumes(encryption: EncryptionConfig) -> Mounts:
    outer = _encrypted(encryption)
    return {
        "docs": {
            **outer,
            "logical_volume": f"{_LVM_GROUP}/my-docs",
            "drive": {"filesystem": "ext4", "size": "50MiB"},
        },
        "photos": {
            **outer,
            "logical_volume": f"{_LVM_GROUP}/photos",
            "drive": {"filesystem": "btrfs", "filesystem_label": "photos"},
        },
    }


# The polkit rule of the storage host names the LUKS volumes that nbkp may look into.
_LUKS_WITH_PARTITIONS = "70617274-0000-4000-8000-000000000010"


def _inner_partitions(encryption: EncryptionConfig) -> Mounts:
    outer = _encrypted(encryption)
    if encryption is LUKS:
        outer["device_uuid"] = _LUKS_WITH_PARTITIONS
    return {
        "docs": {
            **outer,
            "volume_uuid": _new(),
            "drive": {"filesystem": "ext4", "size": "50MiB"},
        },
        "photos": {
            **outer,
            "volume_uuid": _new(),
            "drive": {"filesystem": "ext4", "filesystem_label": "photos"},
        },
    }


_needs_lvm = pytest.mark.needs(Capability.REMOTE_LVM)
_needs_inner = pytest.mark.needs(Capability.REMOTE_INNER_PARTITIONS)
_needs_veracrypt = pytest.mark.needs(Capability.REMOTE_VERACRYPT)

_LAYOUTS = [
    pytest.param(_side_by_side(), id="side-by-side"),
    pytest.param(_logical_volumes(LUKS), id="luks-lvm", marks=_needs_lvm),
    pytest.param(_inner_partitions(LUKS), id="luks-partitions", marks=_needs_inner),
    pytest.param(_alone(VERACRYPT), id="veracrypt", marks=_needs_veracrypt),
    pytest.param(
        _logical_volumes(VERACRYPT),
        id="veracrypt-lvm",
        marks=[_needs_veracrypt, _needs_lvm],
    ),
    pytest.param(
        _inner_partitions(VERACRYPT),
        id="veracrypt-partitions",
        marks=[_needs_veracrypt, _needs_inner],
    ),
]


@pytest.fixture
def disk(storage_endpoint: SshEndpoint) -> Generator[str]:
    with throwaway_disk(storage_endpoint, "layouts") as link:
        yield link


def _kinds(config: Config) -> set[CreationKind]:
    plan = plan_creation(config, resolve_all_endpoints(config))
    return {creation.kind for creation in plan}


def _use(endpoint: SshEndpoint, config: Config) -> None:
    """Write to each volume and check it, while nbkp has them mounted."""
    failures = list[object]()
    with managed_mount(
        config,
        resolve_all_endpoints(config),
        lambda _: SecretStr(PASSPHRASE),
        on_mount_end=lambda _, result: (
            failures.append(mount_failure_detail(result))
            if not result.success
            else None
        ),
    ) as (mounted, _):
        assert not failures
        paths = {str(volume.path) for volume in mounted.volumes.values()}
        assert len(paths) == len(config.volumes)
        for path in paths:
            # As the user of nbkp, who is not root.
            ssh_run(endpoint, ["touch", str(Path(path) / "file")])
        assert_all_match(endpoint, config)


def _assert_all_is_closed(endpoint: SshEndpoint, disk: str) -> None:
    left = ssh_exec(endpoint, f"udevadm settle; lsblk -nro TYPE $(readlink -f {disk})")
    assert set(left.stdout.split()) <= {"loop", "part"}, left.stdout


@pytest.mark.parametrize("mounts", _LAYOUTS)
def test_a_disk_with_several_volumes(
    mounts: Mounts,
    disk: str,
    storage_endpoint: SshEndpoint,
) -> None:
    config = config_of(storage_endpoint, disk, mounts)
    assert _kinds(config) == {CreationKind.READY}
    script = creation_script(config)

    code, said = run_creation(storage_endpoint, script, mounts)

    assert code == 0, said
    _assert_all_is_closed(storage_endpoint, disk)
    assert _kinds(config) == {CreationKind.EXISTS}
    _use(storage_endpoint, config)
    _assert_all_is_closed(storage_endpoint, disk)
    # Again: it asks nothing, and changes nothing.
    done = run_as_root(storage_endpoint, script)
    assert done.returncode == 0, done.stderr
    assert "already there" in done.stdout
    _use(storage_endpoint, config)


@pytest.mark.parametrize("mounts", _LAYOUTS)
def test_a_script_that_was_stopped_starts_the_disk_over(
    mounts: Mounts,
    disk: str,
    storage_endpoint: SshEndpoint,
) -> None:
    """Stopped once the last volume is formatted, when the most is open."""
    config = config_of(storage_endpoint, disk, mounts)
    script = creation_script(config)
    before, last, after = script.rpartition("    give_to ")
    stopped = f"{before}    stop stopped\n{last}{after}"
    code, said = run_creation(storage_endpoint, stopped, mounts)
    assert code == 1, said
    assert "stopped" in said
    _assert_all_is_closed(storage_endpoint, disk)
    assert _kinds(config) == {CreationKind.UNFINISHED}

    code, said = run_creation(storage_endpoint, script, mounts)

    assert code == 0, said
    assert "Starting it over" in said
    _use(storage_endpoint, config)
