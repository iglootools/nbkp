"""Tests for `disks detect`: finding the UUIDs that the config does not have yet."""

import json
from pathlib import Path

import pytest
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import DISKS_FILE, DriveConfig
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
        "To add them to disks.yaml, add --write.",
    ]
    before = (tmp_path / DISKS_FILE).read_text()
    assert LOCKED not in before

    written = _run(tmp_path, *args, "--write", encrypted=True)

    assert written.exit_code == 0, written.output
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
