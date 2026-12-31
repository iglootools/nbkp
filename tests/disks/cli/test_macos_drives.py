"""Tests for `disks status` and `disks add` on the drives of a Mac."""

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    DISKS_FILE,
    ApfsMountConfig,
    Config,
    CredentialId,
    LocalVolume,
    NewVolumeConfig,
    SyncsFile,
    VolumeSlug,
    load_config,
)
from tests.fakes import FakeCommandRunner, fake_runtime
from tests.fixtures.cli import runner
from tests.mountengine._macos import FakeMac, plist

_KNOWN = "11111111-1111-4111-8111-111111111111"
_NEW = "22222222-2222-4222-8222-222222222222"
_OTHER = "33333333-3333-4333-8333-333333333333"

type _Raw = dict[str, object]


def _apfs(name: str, label: str, uuid: str | None, **more: object) -> _Raw:
    return {
        "DeviceIdentifier": name,
        "VolumeName": label,
        **({"VolumeUUID": uuid} if uuid is not None else {}),
        **more,
    }


def _container(name: str, store: str, *volumes: _Raw) -> _Raw:
    return {
        "DeviceIdentifier": name,
        "APFSPhysicalStores": [{"DeviceIdentifier": store}],
        "APFSVolumes": list(volumes),
    }


def _disk(name: str, *partitions: _Raw) -> _Raw:
    return {
        "DeviceIdentifier": name,
        "Size": 1_000_000_000_000,
        "Partitions": list(partitions),
    }


def _part(name: str, **more: object) -> _Raw:
    return {"DeviceIdentifier": name, "DiskUUID": _OTHER, **more}


_SYSTEM = (
    _disk("disk0", _part("disk0s2")),
    _container("disk3", "disk0s2", _apfs("disk3s1", "Mac", _OTHER, MountPoint="/")),
)


def _mac(
    physical: tuple[_Raw, ...],
    containers: tuple[_Raw, ...] = (),
    **info: _Raw,
) -> FakeMac:
    """Return a Mac with these disks, and what `diskutil info` says of a device."""
    commands = FakeCommandRunner()
    # The first rule that matches wins, so the longer command comes first.
    commands.on(
        *("diskutil", "list", "-plist", "physical"),
        returns=plist({"AllDisksAndPartitions": list(physical)}),
    )
    commands.on(
        *("diskutil", "list", "-plist"),
        returns=plist({"AllDisksAndPartitions": [*physical, *containers]}),
    )
    for name, said in info.items():
        commands.on("diskutil", "info", "-plist", name, returns=plist(said))
    gone = {"Error": True, "ErrorMessage": "Could not find disk"}
    return FakeMac(commands.on("diskutil", "info", returns=plist(gone)))


def _run(tmp_path: Path, mac: FakeMac, *args: str) -> Result:
    known = LocalVolume(slug="known", mount=ApfsMountConfig(volume_uuid=_KNOWN))
    volumes = Config(volumes={"known": known}).model_dump(
        mode="json",
        by_alias=True,
        exclude_none=True,
        include={"volumes"},
    )
    entries = {
        slug: {k: v for k, v in volume.items() if k != "slug"}
        for slug, volume in volumes["volumes"].items()
    }
    (tmp_path / DISKS_FILE).write_text(yaml.safe_dump({"volumes": entries}))
    return runner.invoke(
        app,
        ["disks", *args, "-c", str(tmp_path)],
        obj=fake_runtime(run=mac, platform="darwin"),
    )


def test_shows_the_disks_of_a_mac_that_no_volume_uses(tmp_path: Path) -> None:
    mac = _mac(
        (
            _SYSTEM[0],
            _disk(
                "disk4",
                _part("disk4s1", VolumeName="EFI", VolumeUUID=_OTHER),
                _part("disk4s2"),
            ),
        ),
        (_SYSTEM[1], _container("disk5", "disk4s2", _apfs("disk5s1", "ssd", _NEW))),
        disk4={"MediaName": "A Drive"},
        disk4s1={"FilesystemType": "msdos"},
        disk5s1={"FilesystemType": "apfs", "Locked": True},
    )

    result = _run(tmp_path, mac, "status")

    assert result.exit_code == 0, result.output
    _, shown = result.stdout.split("Disks that no volume of the config uses:\n")
    assert shown.splitlines() == [
        "localhost",
        "  /dev/disk0 (1 TB)",
        "    the system of this host",
        "  /dev/disk4 (1 TB, A Drive)",
        "    /dev/disk4s1: msdos, label EFI",
        "    /dev/disk5s1: apfs, encrypted, label ssd",
    ]
    assert {tuple(cmd[:2]) for cmd in mac.commands.commands} == {
        ("diskutil", "list"),
        ("diskutil", "info"),
    }


def test_a_mac_that_cannot_be_read_is_reported(tmp_path: Path) -> None:
    said = {"Error": True, "ErrorMessage": "not today"}
    mac = FakeMac(FakeCommandRunner().on("diskutil", "list", returns=plist(said)))

    result = _run(tmp_path, mac, "status", "-o", "json")

    [host] = json.loads(result.stdout)["hosts"]
    assert host["problem"]["kind"] == "probe-failed"
    assert "not today" in host["problem"]["detail"]


@pytest.mark.parametrize("encrypted", [True, False])
def test_an_apfs_drive_becomes_a_volume_that_loads(
    tmp_path: Path,
    *,
    encrypted: bool,
) -> None:
    mac = _mac(
        (_disk("disk4", _part("disk4s2")),),
        (_container("disk5", "disk4s2", _apfs("disk5s1", "ssd", _NEW)),),
        disk5s1={"FileVault": encrypted},
    )

    result = _run(tmp_path, mac, "add", "ssd", "--disk", "/dev/disk4", "--write")

    assert result.exit_code == 0, result.output
    assert ("The passphrase to store for it is ssd." in result.stdout) is encrypted
    loaded = load_config(tmp_path, syncs=SyncsFile.IGNORED)
    assert loaded.volumes[VolumeSlug("ssd")] == LocalVolume(
        slug="ssd",
        mount=ApfsMountConfig(
            volume_uuid=_NEW,
            passphrase_id=CredentialId("ssd") if encrypted else None,
        ),
    )


_ONE = _apfs("disk5s1", "one", _NEW)


def _holding(*volumes: _Raw) -> FakeMac:
    """Return a Mac with one drive, whose APFS container holds *volumes*."""
    drive = _disk("disk4", _part("disk4s2"))
    return _mac((drive,), (_container("disk5", "disk4s2", *volumes),))


@pytest.mark.parametrize(
    ("mac", "args", "encrypted"),
    [
        (_mac((_disk("disk4"),)), (), True),
        (_holding(_ONE), ("--new",), True),
        (_holding(_ONE), ("--new", "--no-encryption"), False),
    ],
)
def test_a_new_apfs_volume_is_described_for_the_script(
    tmp_path: Path,
    mac: FakeMac,
    args: tuple[str, ...],
    *,
    encrypted: bool,
) -> None:
    command = ("add", "ssd", "--disk", "/dev/disk4", "--write", *args)

    result = _run(tmp_path, mac, *command)

    assert result.exit_code == 0, result.output
    assert "disks create-script" in result.stdout
    loaded = load_config(tmp_path, syncs=SyncsFile.IGNORED)
    mount = loaded.volumes[VolumeSlug("ssd")].mount
    assert mount == ApfsMountConfig(
        passphrase_id=CredentialId("ssd") if encrypted else None,
        drive=NewVolumeConfig(),
    )


@pytest.mark.parametrize(
    ("mac", "status", "said"),
    [
        (
            _mac((_disk("disk4", _part("disk4s1")),)),
            "no-apfs-volume",
            "only mounts the APFS",
        ),
        (
            _holding(_ONE, _apfs("disk5s2", "two", _OTHER)),
            "several",
            "`volume-uuid`",
        ),
        (_holding(_apfs("disk5s1", "one", None)), "no-uuid", "no UUID"),
        (
            _holding(_apfs("disk5s1", "one", _KNOWN)),
            "already-described",
            "the drive of known already.",
        ),
    ],
)
def test_says_why_a_disk_of_a_mac_cannot_be_described(
    tmp_path: Path,
    mac: FakeMac,
    status: str,
    said: str,
) -> None:
    command = ("add", "ssd", "--disk", "/dev/disk4")

    human = _run(tmp_path, mac, *command)
    machine = _run(tmp_path, mac, *command, "-o", "json")

    assert (human.exit_code, machine.exit_code) == (1, 1)
    assert said in human.stderr
    assert json.loads(machine.stdout)["status"] == status
