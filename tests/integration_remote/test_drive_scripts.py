"""
Integration tests: the scripts of ``disks create-script`` and ``fix-script``, on images.

What a script made is checked by nbkp, and by the script of ``disks check-script``.
"""

import uuid
from collections.abc import Generator
from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    DriveConfig,
    LuksEncryptionConfig,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
)
from nbkp.disks.check import DriveCheckKind, check_drives
from nbkp.disks.create import CreationKind, creation_scripts, plan_creation
from nbkp.disks.detect import DetectionKind, detect_drives
from nbkp.disks.fix import fix_scripts
from nbkp.disks.session import managed_mount
from nbkp.mountengine.comparison import CheckOutcome, DriveField
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.throwaway import run_as_root, throwaway_disk
from tests._runtimes import Capability
from tests._storage_fixtures import LUKS_PASSPHRASE, ssh_run
from tests._storage_fixtures.drives import (
    check_both_ways,
    outcomes,
)

pytestmark = pytest.mark.needs(Capability.THROWAWAY_DISKS)

_NAME = "new-drive"


@pytest.fixture
def disk(storage_endpoint: SshEndpoint) -> Generator[str]:
    with throwaway_disk(storage_endpoint, "scripts") as link:
        yield link


def _config(endpoint: SshEndpoint, mount: UdisksMountConfig) -> Config:
    volume = RemoteVolume(slug=_NAME, ssh_endpoint=endpoint.slug, mount=mount)
    return Config(
        ssh_endpoints={endpoint.slug: endpoint},
        volumes={volume.slug: volume},
    )


def _encrypted(disk: str) -> UdisksMountConfig:
    return UdisksMountConfig(
        device_uuid=str(uuid.uuid4()),
        encryption=LuksEncryptionConfig(passphrase_id="new", weak_key_derivation=True),
        drive=DriveConfig(
            disk=disk,
            partition_label="new drive",
            encryption_label="new-crypt",
            filesystem="btrfs",
            filesystem_label="new-data",
        ),
    )


def _plain(disk: str, filesystem: str) -> UdisksMountConfig:
    chosen = str(uuid.uuid4())
    has_uuid = filesystem != "exfat"
    return UdisksMountConfig(
        device_uuid=chosen if has_uuid else None,
        partition_uuid=None if has_uuid else chosen,
        drive=DriveConfig(
            disk=disk,
            partition_label="new drive",
            filesystem=filesystem,
            filesystem_label="new-data",
        ),
    )


def _create(
    endpoint: SshEndpoint,
    config: Config,
    typed: str,
    destroy_data: tuple[str, ...] = (),
) -> tuple[int, str]:
    """Run the script that creates the drive, and answer what it asks with *typed*."""
    return _run_script(endpoint, _script(config, destroy_data), typed)


def _script(config: Config, destroy_data: tuple[str, ...] = ()) -> str:
    resolved = resolve_all_endpoints(config)
    plan = plan_creation(config, resolved, destroy_data=destroy_data)
    [script] = creation_scripts(config, resolved, plan, "nobody").values()
    return script


def _run_script(endpoint: SshEndpoint, script: str, typed: str) -> tuple[int, str]:
    done = run_as_root(endpoint, script, typed)
    return done.returncode, done.stdout + done.stderr


def _plan(config: Config) -> CreationKind:
    [creation] = plan_creation(config, resolve_all_endpoints(config))
    return creation.kind


_ANSWERS = f"{_NAME}\n{LUKS_PASSPHRASE}\n{LUKS_PASSPHRASE}\n"


@pytest.mark.parametrize("layout", ["encrypted", "ext4", "xfs", "exfat"])
def test_a_drive_is_created_as_the_config_says(
    layout: str,
    disk: str,
    storage_endpoint: SshEndpoint,
) -> None:
    mount = _encrypted(disk) if layout == "encrypted" else _plain(disk, layout)
    config = _config(storage_endpoint, mount)
    resolved = resolve_all_endpoints(config)
    assert _plan(config) is CreationKind.READY

    script = _script(config)
    code, said = _run_script(storage_endpoint, script, _ANSWERS)

    assert code == 0, said
    assert _plan(config) is CreationKind.EXISTS
    with managed_mount(config, resolved, lambda _: LUKS_PASSPHRASE) as (mounted, _):
        path = mounted.volumes[_NAME].path
        assert path is not None
        # As the user of nbkp, who is not root.
        ssh_run(storage_endpoint, ["touch", str(Path(path) / "file")])
        checked = check_both_ways(storage_endpoint, config)
    assert set(outcomes(checked).values()) == {CheckOutcome.OK}, checked

    # The same script again: it asks nothing, and the drive keeps what it holds.
    code, said = _run_script(storage_endpoint, script, "")
    assert code == 0, said
    assert "already there" in said
    with managed_mount(config, resolved, lambda _: LUKS_PASSPHRASE) as (mounted, _):
        ssh_run(storage_endpoint, ["test", "-e", str(Path(path) / "file")])

    without = mount.model_copy(update={"device_uuid": None, "partition_uuid": None})
    [found] = detect_drives(_config(storage_endpoint, without), resolved)
    assert found.kind is DetectionKind.FOUND
    assert found.uuid == (mount.device_uuid or mount.partition_uuid)


@pytest.mark.parametrize("replan", [False, True], ids=["same-script", "new-script"])
@pytest.mark.parametrize(
    ("layout", "before"),
    [
        # Partitioned, and then encrypted, formatted and given to the backup user.
        ("encrypted", "    printf '%s' "),
        ("encrypted", "    mkfs.btrfs "),
        ("encrypted", "    give_to "),
        ("encrypted", "    finish "),
        ("exfat", "    mkfs.exfat "),
        ("ext4", "    give_to "),
    ],
)
def test_a_script_that_was_stopped_can_be_run_again(
    layout: str,
    before: str,
    disk: str,
    storage_endpoint: SshEndpoint,
    *,
    replan: bool,
) -> None:
    mount = _encrypted(disk) if layout == "encrypted" else _plain(disk, layout)
    config = _config(storage_endpoint, mount)
    script = _script(config)
    functions, start, creation = script.partition("create_1() {")
    stopped = creation.replace(before, f"    stop stopped\n{before}", 1)
    code, said = _run_script(storage_endpoint, functions + start + stopped, _ANSWERS)
    assert code == 1, said
    assert "stopped" in said
    assert _plan(config) is CreationKind.UNFINISHED

    again = _script(config) if replan else script
    code, said = _run_script(storage_endpoint, again, _ANSWERS)

    assert code == 0, said
    assert "Starting it over" in said
    assert _plan(config) is CreationKind.EXISTS
    resolved = resolve_all_endpoints(config)
    with managed_mount(config, resolved, lambda _: LUKS_PASSPHRASE):
        checked = check_both_ways(storage_endpoint, config)
    assert set(outcomes(checked).values()) == {CheckOutcome.OK}, checked


def test_a_disk_is_not_touched_without_its_name(
    disk: str,
    storage_endpoint: SshEndpoint,
) -> None:
    config = _config(storage_endpoint, _plain(disk, "ext4"))

    code, said = _create(storage_endpoint, config, "yes\n")

    assert code == 1
    assert "not confirmed" in said
    assert _plan(config) is CreationKind.READY


def test_a_disk_that_holds_something_is_only_erased_when_told(
    disk: str,
    storage_endpoint: SshEndpoint,
) -> None:
    first = _config(storage_endpoint, _plain(disk, "ext4"))
    resolved = resolve_all_endpoints(first)
    code, said = _create(storage_endpoint, first, _ANSWERS)
    assert code == 0, said
    second = _config(storage_endpoint, _encrypted(disk))
    [creation] = plan_creation(second, resolved)
    assert creation.kind is CreationKind.WOULD_DESTROY_DATA
    assert [held.filesystem for held in creation.contents] == ["ext4"]
    assert not creation_scripts(second, resolved, [creation], "nobody")

    code, said = _create(storage_endpoint, second, _ANSWERS, (_NAME,))

    assert code == 0, said
    assert _plan(second) is CreationKind.EXISTS


def test_the_script_refuses_a_disk_that_was_filled_since(
    disk: str,
    storage_endpoint: SshEndpoint,
) -> None:
    late = _config(storage_endpoint, _encrypted(disk))
    resolved = resolve_all_endpoints(late)
    [script] = creation_scripts(
        late,
        resolved,
        plan_creation(late, resolved),
        "nobody",
    ).values()
    first = _config(storage_endpoint, _plain(disk, "xfs"))
    code, said = _create(storage_endpoint, first, _ANSWERS)
    assert code == 0, said

    done = run_as_root(storage_endpoint, script, _ANSWERS)

    assert done.returncode == 1
    assert "is not blank" in done.stderr
    assert _plan(first) is CreationKind.EXISTS


@pytest.mark.parametrize("layout", ["encrypted", "ext4", "xfs", "exfat"])
def test_wrong_labels_are_fixed(
    layout: str,
    disk: str,
    storage_endpoint: SshEndpoint,
) -> None:
    mount = _encrypted(disk) if layout == "encrypted" else _plain(disk, layout)
    code, said = _create(storage_endpoint, _config(storage_endpoint, mount), _ANSWERS)
    assert code == 0, said
    assert mount.drive is not None
    labels = {"partition_label": "it's mine", "filesystem_label": "renamed"}
    if layout == "encrypted":
        labels["encryption_label"] = "renamed-crypt"
    config = _config(
        storage_endpoint,
        mount.model_copy(update={"drive": mount.drive.model_copy(update=labels)}),
    )
    resolved = resolve_all_endpoints(config)
    wrong = {DriveField(name) for name in labels}

    def fix() -> None:
        checks = check_drives(config, resolved)
        scripts = fix_scripts(config, resolved, checks)
        for script in scripts.values():
            done = run_as_root(storage_endpoint, script)
            assert done.returncode == 0, done.stdout + done.stderr

    # Only an encrypted drive has to be open for its label to be read.
    if layout == "encrypted":
        with managed_mount(config, resolved, lambda _: LUKS_PASSPHRASE):
            before = check_both_ways(storage_endpoint, config)
            fix()
            after = check_both_ways(storage_endpoint, config)
    else:
        before = check_both_ways(storage_endpoint, config)
        fix()
        after = check_both_ways(storage_endpoint, config)

    assert before.kind is DriveCheckKind.CHECKED
    assert {
        field for field, o in outcomes(before).items() if o is CheckOutcome.MISMATCH
    } == wrong
    assert set(outcomes(after).values()) == {CheckOutcome.OK}, after
