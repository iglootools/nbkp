"""Tests for `disks fix-script`. The script itself runs in the integration tests."""

import json
import subprocess
from pathlib import Path

from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    DISKS_FILE,
    Config,
    DriveConfig,
    LocalVolume,
    UdisksMountConfig,
)
from nbkp.config.testkit import write_config
from tests.disks.cli.drives import LOCKED, LUKS, OTHER, PLAIN, UNLOCKED, device, host
from tests.fakes import FakeCommandRunner, completed, fake_runtime
from tests.fixtures.cli import runner


def _run(
    tmp_path: Path,
    mount: UdisksMountConfig,
    *args: str,
    run: FakeCommandRunner | None = None,
) -> Result:
    volume = LocalVolume(slug="drive", mount=mount)
    write_config(tmp_path, Config(volumes={"drive": volume}))
    return runner.invoke(
        app,
        ["disks", "fix-script", "-c", str(tmp_path), *args],
        obj=fake_runtime(run=run if run is not None else host()),
    )


def _mount(uuid: str = UNLOCKED, **drive: str) -> UdisksMountConfig:
    return UdisksMountConfig(
        device_uuid=uuid,
        encryption=LUKS,
        drive=DriveConfig(**drive),
    )


def test_says_what_the_script_changes(tmp_path: Path) -> None:
    mount = _mount(partition_label="my drive", filesystem_label="b")

    result = _run(tmp_path, mount)

    assert result.exit_code == 0, result.output
    assert result.stderr.splitlines() == [
        "drive",
        "  ⚠ would change partition-label: none to my drive",
    ]


def test_the_script_gives_every_label_of_the_config(tmp_path: Path) -> None:
    mount = _mount(
        partition_label="it's mine",
        encryption_label="crypt-b",
        filesystem_label="data",
    )

    result = _run(tmp_path, mount)

    assert result.exit_code == 0, result.output
    script = result.stdout
    assert f"device=$(readlink -f /dev/disk/by-uuid/{UNLOCKED} || :)\n" in script
    assert "partition_label \"$device\" 'it'\"'\"'s mine'" in script
    assert 'encryption_label "$device" crypt-b' in script
    assert 'filesystem=$(unlocked "$device")' in script
    assert 'filesystem_label "$filesystem" data' in script
    checked = subprocess.run(["sh", "-n"], input=script, text=True, check=False)
    assert checked.returncode == 0


def test_nothing_to_fix(tmp_path: Path) -> None:
    result = _run(tmp_path, _mount(filesystem_label="b"))

    assert (result.exit_code, result.stdout) == (0, "")
    assert "nothing to fix" in result.stderr


def test_what_is_more_than_a_name_is_left_and_fails(tmp_path: Path) -> None:
    mount = _mount(filesystem="xfs", filesystem_label="data")

    result = _run(tmp_path, mount, "-o", "json")

    assert result.exit_code == 1
    answer = json.loads(result.stdout)
    [volume] = answer["volumes"]
    assert [change["field"] for change in volume["changes"]] == ["filesystem-label"]
    assert [other["field"] for other in volume["not_fixable"]] == ["filesystem"]
    assert len(answer["scripts"]) == 1
    path = tmp_path / DISKS_FILE
    assert f"Correct {path}, or the drive" in _run(tmp_path, mount).stderr


def test_the_label_inside_a_locked_drive_is_not_guessed(tmp_path: Path) -> None:
    mount = _mount(LOCKED, filesystem_label="data")

    result = _run(tmp_path, mount, "-o", "json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["scripts"] == []


def test_a_drive_that_is_not_attached_is_not_a_failure(tmp_path: Path) -> None:
    result = _run(tmp_path, _mount(OTHER[:-1] + "9", filesystem_label="x"))

    assert result.exit_code == 0, result.output
    assert "not attached" in result.stderr


def test_a_drive_that_cannot_be_read_fails(tmp_path: Path) -> None:
    run = FakeCommandRunner().on("lsblk", returns=completed(1, stderr="broken"))
    mount = UdisksMountConfig(
        device_uuid=PLAIN,
        drive=DriveConfig(filesystem_label="x"),
    )

    result = _run(tmp_path, mount, run=run)

    assert result.exit_code == 1
    assert "broken" in result.stderr


def test_the_name_of_a_drive_that_is_not_finished_is_left(tmp_path: Path) -> None:
    """Changing it would make the drive look finished."""
    part = device(
        "/dev/sde1",
        "part",
        fstype="ext4",
        uuid=OTHER,
        partlabel="nbkp-unfinished",
    )
    mount = UdisksMountConfig(
        device_uuid=OTHER,
        drive=DriveConfig(partition_label="mine"),
    )

    result = _run(
        tmp_path,
        mount,
        run=host(device("/dev/sde", "disk", part)),
    )

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "run the script of nbkp disks create-script again" in result.stderr
