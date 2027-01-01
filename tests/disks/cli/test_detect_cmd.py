"""Tests for `disks detect`: finding the UUIDs that the config does not have yet."""

import json
import os
from pathlib import Path

import pytest
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    DISKS_FILE,
    FRAGMENT_DIRS,
    DriveConfig,
    SyncsFile,
    UdisksMountConfig,
    VolumeSlug,
    load_config,
)
from tests.disks.cli.drives import (
    LOCKED,
    PLAIN,
    UNLOCKED,
    VERACRYPT,
    device,
    host,
    luks,
)
from tests.fakes import FakeCommandRunner, completed, fake_runtime
from tests.fixtures.cli import runner

_CONFIG = """\
# My drives.
volumes:
  drive:
    type: local # the one in the drawer
    mount:
      engine: udisks
      drive:
        {drive}
"""
_ENCRYPTED = """\
{drive}
      encryption:
        type: luks
        passphrase-id: p
"""


def _run(
    tmp_path: Path,
    drive: str,
    *args: str,
    encrypted: bool = False,
    run: FakeCommandRunner | None = None,
) -> Result:
    described = _ENCRYPTED.format(drive=drive).rstrip() if encrypted else drive
    (tmp_path / DISKS_FILE).write_text(_CONFIG.format(drive=described))
    return runner.invoke(
        app,
        ["disks", "detect", "-c", str(tmp_path), *args],
        obj=fake_runtime(run=run if run is not None else host()),
    )


_EXFAT = device(
    "/dev/sdg",
    "disk",
    device(
        "/dev/sdg1",
        "part",
        fstype="exfat",
        uuid="ABCD-1234",
        label="usb",
        partuuid=VERACRYPT,
    ),
)


def test_finds_a_drive_by_its_disk_and_writes_its_uuid(tmp_path: Path) -> None:
    args = ("disk: /dev/disk/by-id/usb-A",)

    shown = _run(tmp_path, *args, encrypted=True)

    assert shown.exit_code == 0, shown.output
    assert shown.stdout.splitlines() == [
        "drive",
        f"  ✓ device-uuid: {LOCKED} (/dev/sda1)",
        "  ✓ partition-label: my drive",
        "  ✓ encryption-label: crypt-a",
        (
            "  — its filesystem does not show, as it is locked. `nbkp disks mount`"
            " unlocks it"
        ),
        "",
        "To add them, add --write. It changes:",
        f"  {(tmp_path / DISKS_FILE).resolve()}",
    ]
    before = (tmp_path / DISKS_FILE).read_text()
    assert LOCKED not in before

    written = _run(tmp_path, *args, "--write", encrypted=True)

    assert written.exit_code == 0, written.output
    assert written.stdout.splitlines()[-1] == (
        f"Updated drive in {(tmp_path / DISKS_FILE).resolve()}:"
        " device-uuid, partition-label, encryption-label"
    )
    after = (tmp_path / DISKS_FILE).read_text()
    assert after == before.replace(
        "engine: udisks\n",
        f"engine: udisks\n      device-uuid: {LOCKED}\n",
    ).replace(
        "      drive:\n",
        "      drive:\n"
        "        partition-label: my drive\n"
        "        encryption-label: crypt-a\n",
    )
    assert [p.name for p in tmp_path.iterdir()] == [DISKS_FILE]


@pytest.mark.parametrize(
    ("drive", "encrypted", "uuid"),
    [
        ("partition-label: my drive", True, LOCKED),
        ("encryption-label: crypt-a", True, LOCKED),
        ("filesystem-label: plain", False, PLAIN),
    ],
)
def test_finds_a_drive_by_a_label(
    tmp_path: Path,
    drive: str,
    uuid: str,
    *,
    encrypted: bool,
) -> None:
    result = _run(tmp_path, drive, "-o", "json", encrypted=encrypted)

    assert result.exit_code == 0, result.output
    [found] = json.loads(result.stdout)["volumes"]
    assert (found["status"], found["key"], found["uuid"]) == (
        "found",
        "device-uuid",
        uuid,
    )


def test_exfat_is_found_by_its_partition(tmp_path: Path) -> None:
    result = _run(tmp_path, "filesystem-label: usb", run=host(_EXFAT))

    assert result.exit_code == 0, result.output
    assert f"  ✓ partition-uuid: {VERACRYPT} (/dev/sdg1)" in result.stdout


@pytest.mark.parametrize(
    "described",
    ["filesystem-label: usb", "{filesystem-label: usb, filesystem: exfat}"],
)
def test_exfat_without_a_partition_is_found_by_its_short_id(
    tmp_path: Path,
    described: str,
) -> None:
    run = host(
        device("/dev/sdg", "disk", fstype="exfat", uuid="ABCD-1234", label="usb"),
    )

    result = _run(tmp_path, described, "--write", run=run)

    assert result.exit_code == 0, result.output
    assert "  ✓ device-uuid: ABCD-1234 (/dev/sdg)" in result.stdout
    config = load_config(tmp_path, syncs=SyncsFile.IGNORED)
    mount = config.volumes[VolumeSlug("drive")].mount
    assert isinstance(mount, UdisksMountConfig)
    assert mount.device_uuid == "ABCD-1234"
    assert mount.drive is not None
    assert mount.drive.filesystem == "exfat"


def test_fat_without_a_partition_has_no_uuid_to_be_found_by(tmp_path: Path) -> None:
    run = host(
        device("/dev/sdg", "disk", fstype="vfat", uuid="ABCD-1234", label="usb"),
    )

    result = _run(tmp_path, "filesystem-label: usb", "-o", "json", run=run)

    [found] = json.loads(result.stdout)["volumes"]
    assert (found["status"], found["uuid"]) == ("no-uuid", None)


@pytest.mark.parametrize(
    ("drive", "run", "said"),
    [
        pytest.param(
            "filesystem-label: twice",
            host(
                device("/dev/sda", "disk", fstype="ext4", uuid=PLAIN, label="twice"),
                device("/dev/sdb", "disk", fstype="ext4", uuid=LOCKED, label="twice"),
            ),
            "several fit",
            id="several",
        ),
        pytest.param(
            "disk: /dev/disk/by-id/usb-E",
            host(),
            "nothing that fits its config",
            id="blank",
        ),
        pytest.param(
            "disk: /dev/disk/by-id/usb-A",
            host(device("/dev/sda", "disk", luks("/dev/sda1", LOCKED))),
            "holds",
            id="encrypted-though-the-config-is-not",
        ),
        pytest.param(
            "filesystem-label: gone",
            host(),
            "no drive that is attached",
            id="not-attached",
        ),
        pytest.param(
            "filesystem-label: old",
            host(
                device("/dev/sda", "disk", fstype="vfat", uuid="ABCD-1", label="old"),
            ),
            "no UUID that the config can name it by",
            id="no-uuid",
        ),
        pytest.param(
            "filesystem-label: any",
            FakeCommandRunner().on("lsblk", returns=completed(1, stderr="no lsblk")),
            "no lsblk",
            id="not-read",
        ),
    ],
)
def test_says_why_a_drive_was_not_found(
    tmp_path: Path,
    drive: str,
    run: FakeCommandRunner,
    said: str,
) -> None:
    result = _run(tmp_path, drive, "--write", run=run)

    assert result.exit_code == 1
    assert said in result.stdout
    assert "uuid" not in (tmp_path / DISKS_FILE).read_text()


_UNLOCKED = f"""\
volumes:
  # My drive.
  drive:
    type: local
    mount:
      engine: udisks
      device-uuid: {UNLOCKED}
      encryption:
        type: luks
        passphrase-id: p

  # Another one.
  other:
    type: local
    path: /srv
"""


def test_what_the_config_leaves_out_is_read_from_the_drive(tmp_path: Path) -> None:
    (tmp_path / DISKS_FILE).write_text(_UNLOCKED)

    result = runner.invoke(
        app,
        ["disks", "detect", "-c", str(tmp_path), "--write"],
        obj=fake_runtime(run=host()),
    )

    assert result.exit_code == 0, result.output
    assert (tmp_path / DISKS_FILE).read_text() == _UNLOCKED.replace(
        "      encryption:",
        "      drive:\n"
        "        disk: /dev/disk/by-id/usb-B\n"
        "        filesystem: btrfs\n"
        "        filesystem-label: b\n"
        "      encryption:",
    )


def test_a_drive_that_is_described_as_a_whole_is_left_alone(tmp_path: Path) -> None:
    drive = f"""\
disk: /dev/disk/by-id/usb-A
        partition-label: a
        filesystem: ext4
        filesystem-label: a
      device-uuid: {PLAIN}"""
    result = _run(tmp_path, drive)

    assert result.exit_code == 0, result.output
    assert "describes every drive already" in result.stdout


def test_a_drive_that_is_away_is_no_error_when_its_uuid_is_known(
    tmp_path: Path,
) -> None:
    result = _run(tmp_path, f"filesystem: ext4\n      device-uuid: {VERACRYPT}")

    assert result.exit_code == 0, result.output
    assert "— it is not attached" in result.stdout


def _two_files(tmp_path: Path) -> tuple[Path, Path]:
    """Write a volume to ``disks.yaml`` and another to ``disks.d/``, without a UUID."""
    first = tmp_path / DISKS_FILE
    second = tmp_path / FRAGMENT_DIRS[DISKS_FILE] / "b.yaml"
    second.parent.mkdir()
    first.write_text(_CONFIG.format(drive="disk: /dev/disk/by-id/usb-A"))
    second.write_text(
        _CONFIG.replace("  drive:\n    type", "  other:\n    type").format(
            drive="disk: /dev/disk/by-id/usb-A",
        ),
    )
    return first.resolve(), second.resolve()


def _detect(tmp_path: Path, *args: str) -> Result:
    disk = device("/dev/sda", "disk", fstype="ext4", uuid=PLAIN)
    return runner.invoke(
        app,
        ["disks", "detect", "-c", str(tmp_path), "--write", *args],
        obj=fake_runtime(run=host(disk)),
    )


def test_each_volume_is_updated_in_the_file_that_defines_it(tmp_path: Path) -> None:
    first, second = _two_files(tmp_path)

    result = _detect(tmp_path)

    assert result.exit_code == 0, result.output
    assert PLAIN in first.read_text()
    assert PLAIN in second.read_text()
    assert f"Updated drive in {first}: device-uuid" in result.stdout
    assert f"Updated other in {second}: device-uuid" in result.stdout
    assert {*load_config(tmp_path, syncs=SyncsFile.IGNORED).volumes} == {
        "drive",
        "other",
    }


def test_a_file_with_nothing_to_add_is_not_touched(tmp_path: Path) -> None:
    first, second = _two_files(tmp_path)
    before = first.stat()

    result = _detect(tmp_path, "-v", "other", "-o", "json")

    [volume] = json.loads(result.stdout)["volumes"]
    assert (volume["volume"], volume["file"]) == ("other", str(second))
    assert volume["written"]
    assert (first.stat().st_ino, first.stat().st_mtime_ns) == (
        before.st_ino,
        before.st_mtime_ns,
    )


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes anywhere")
@pytest.mark.parametrize("output", ["human", "json"])
def test_says_what_was_written_before_a_file_that_cannot_be(
    tmp_path: Path,
    output: str,
) -> None:
    first, second = _two_files(tmp_path)
    second.parent.chmod(0o500)
    try:
        result = _detect(tmp_path, "-o", output)
    finally:
        second.parent.chmod(0o700)

    assert result.exit_code == 1
    assert PLAIN in first.read_text()
    assert PLAIN not in second.read_text()
    if output == "json":
        assert json.loads(result.stdout)["error"]["written"] == [str(first)]
    else:
        assert f"Updated drive in {first}" in result.stdout
        assert str(second) in result.stderr


def test_a_config_it_cannot_write_is_reported(tmp_path: Path) -> None:
    text = _CONFIG.format(drive="disk: /dev/disk/by-id/usb-A")
    (tmp_path / DISKS_FILE).write_text(text)
    tmp_path.chmod(0o500)
    try:
        result = runner.invoke(
            app,
            ["disks", "detect", "-c", str(tmp_path), "--write", "-o", "json"],
            obj=fake_runtime(
                run=host(device("/dev/sda", "disk", fstype="ext4", uuid=PLAIN)),
            ),
        )
    finally:
        tmp_path.chmod(0o700)

    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["reason"] == "write-failed"
    assert (tmp_path / DISKS_FILE).read_text() == text


def test_a_drive_config_says_whether_it_can_be_looked_for() -> None:
    assert DriveConfig(disk="/dev/sda").locates
    assert not DriveConfig(filesystem="ext4").locates
