"""Tests for `disks check`, on what lsblk printed of real drives."""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    ApfsMountConfig,
    Config,
    DriveConfig,
    LocalVolume,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
)
from nbkp.config.testkit import write_config
from tests.disks.cli.drives import (
    LOCKED,
    LUKS,
    LVM,
    OTHER,
    PLAIN,
    UNLOCKED,
    VERACRYPT,
    device,
    host,
    luks,
)
from tests.fakes import FakeCommandRunner, completed, fake_runtime
from tests.fixtures.cli import runner


def _run(
    tmp_path: Path,
    mount: UdisksMountConfig | ApfsMountConfig,
    *args: str,
    run: FakeCommandRunner | None = None,
) -> Result:
    volume = LocalVolume(slug="drive", mount=mount)
    write_config(tmp_path, Config(volumes={"drive": volume}))
    return runner.invoke(
        app,
        ["disks", "check", "-c", str(tmp_path), *args],
        obj=fake_runtime(run=run if run is not None else host()),
    )


def _fields(result: Result) -> dict[str, dict[str, Any]]:
    [drive] = json.loads(result.stdout)
    return {field["field"]: field for field in drive["fields"]}


def _outcomes(result: Result) -> dict[str, str]:
    return {name: field["outcome"] for name, field in _fields(result).items()}


class TestCheck:
    def test_a_locked_drive(self, tmp_path: Path) -> None:
        drive = DriveConfig(
            disk="/dev/disk/by-id/usb-A",
            partition_label="my drive",
            encryption_label="crypt-a",
            filesystem="btrfs",
            filesystem_label="data",
        )
        mount = UdisksMountConfig(device_uuid=LOCKED, encryption=LUKS, drive=drive)

        result = _run(tmp_path, mount)

        assert result.exit_code == 0, result.output
        assert result.stdout.splitlines() == [
            "drive",
            f"  ✓ device-uuid: {LOCKED}",
            "  ✓ disk: /dev/disk/by-id/usb-A",
            "  ✓ partition-label: my drive",
            "  ✓ encryption: luks",
            "  ✓ encryption-label: crypt-a",
            "  — filesystem: btrfs (not checked: the volume is locked)",
            "  — filesystem-label: data (not checked: the volume is locked)",
        ]

    @pytest.mark.parametrize(
        "mount",
        [
            pytest.param(
                UdisksMountConfig(
                    device_uuid=UNLOCKED.upper(),
                    encryption=LUKS,
                    drive=DriveConfig(filesystem="btrfs", filesystem_label="b"),
                ),
                id="unlocked",
            ),
            pytest.param(
                UdisksMountConfig(
                    device_uuid=UNLOCKED,
                    encryption=LUKS,
                    volume_uuid=OTHER,
                    drive=DriveConfig(filesystem="btrfs", filesystem_label="b"),
                ),
                id="inner-volume",
            ),
            pytest.param(
                UdisksMountConfig(
                    device_uuid=LVM,
                    encryption=LUKS,
                    logical_volume="vg/one",
                    drive=DriveConfig(filesystem="ext4", filesystem_label="lv one"),
                ),
                id="lvm",
            ),
            pytest.param(
                UdisksMountConfig(
                    device_uuid=PLAIN,
                    drive=DriveConfig(filesystem="ext4", filesystem_label="plain"),
                ),
                id="not-encrypted",
            ),
        ],
    )
    def test_the_filesystem(self, tmp_path: Path, mount: UdisksMountConfig) -> None:
        result = _run(tmp_path, mount, "-o", "json")

        assert result.exit_code == 0, result.output
        assert set(_outcomes(result).values()) == {"ok"}
        assert "filesystem-label" in _outcomes(result)

    def test_each_mismatch_fails(self, tmp_path: Path) -> None:
        drive = DriveConfig(
            disk="/dev/disk/by-id/usb-A",
            partition_label="other",
            encryption_label="other",
            filesystem="ext4",
            filesystem_label="other",
        )
        mount = UdisksMountConfig(device_uuid=UNLOCKED, encryption=LUKS, drive=drive)

        result = _run(tmp_path, mount)

        assert result.exit_code == 1
        assert result.stdout.splitlines()[2:] == [
            (
                "  ✗ disk: expected /dev/disk/by-id/usb-A, found /dev/sdb"
                " (/dev/disk/by-id/usb-B, /dev/disk/by-id/ata-B)"
            ),
            "  ✗ partition-label: expected other, found none",
            "  ✓ encryption: luks",
            "  ✗ encryption-label: expected other, found none",
            "  ✗ filesystem: expected ext4, found btrfs",
            "  ✗ filesystem-label: expected other, found b",
        ]

    @pytest.mark.parametrize(
        ("mount", "expected", "found"),
        [
            (UdisksMountConfig(device_uuid=LOCKED), None, "luks"),
            (UdisksMountConfig(device_uuid=PLAIN, encryption=LUKS), "luks", None),
        ],
    )
    def test_the_encryption_is_always_checked(
        self,
        tmp_path: Path,
        mount: UdisksMountConfig,
        expected: str | None,
        found: str | None,
    ) -> None:
        result = _run(tmp_path, mount, "-o", "json")

        assert result.exit_code == 1
        encryption = _fields(result)["encryption"]
        assert encryption["outcome"] == "mismatch"
        assert (encryption["expected"], encryption["found"]) == (expected, found)

    def test_veracrypt_cannot_be_recognized(self, tmp_path: Path) -> None:
        mount = UdisksMountConfig(
            partition_uuid=VERACRYPT,
            encryption=VeraCryptEncryptionConfig(passphrase_id="p"),
        )

        result = _run(tmp_path, mount, "-o", "json")

        assert result.exit_code == 0
        assert _outcomes(result) == {
            "partition-uuid": "ok",
            "encryption": "not-checked",
        }

    def test_a_logical_volume_that_does_not_show(self, tmp_path: Path) -> None:
        mount = UdisksMountConfig(
            device_uuid=LVM,
            encryption=LUKS,
            logical_volume="vg/two",
            drive=DriveConfig(filesystem="ext4"),
        )

        result = _run(tmp_path, mount, "-o", "json")

        assert _fields(result)["filesystem"]["reason"] == "not-visible"

    def test_a_drive_and_its_clone(self, tmp_path: Path) -> None:
        clones = [
            device(disk, "disk", luks(f"{disk}1", LOCKED))
            for disk in ("/dev/sda", "/dev/sdb")
        ]
        mount = UdisksMountConfig(device_uuid=LOCKED, encryption=LUKS)

        result = _run(tmp_path, mount, run=host(*clones))

        assert result.exit_code == 1
        assert "a copy of the other: /dev/sda1, /dev/sdb1" in result.stdout

    @pytest.mark.parametrize(
        ("mount", "fields"),
        [
            pytest.param(
                UdisksMountConfig(device_uuid=PLAIN),
                {"partuuid": VERACRYPT, "uuid": PLAIN, "fstype": "btrfs"},
                id="not-encrypted",
            ),
            pytest.param(
                UdisksMountConfig(
                    device_uuid="1234-ABCD",
                    drive=DriveConfig(filesystem="exfat"),
                ),
                # As on two drives that have the same ID by chance.
                {"uuid": "1234-ABCD", "fstype": "exfat"},
                id="exfat",
            ),
            pytest.param(
                UdisksMountConfig(
                    partition_uuid=VERACRYPT,
                    encryption=VeraCryptEncryptionConfig(passphrase_id="p"),
                ),
                {"partuuid": VERACRYPT},
                id="veracrypt",
            ),
        ],
    )
    def test_the_partition_uuid_tells_a_clone(
        self,
        tmp_path: Path,
        mount: UdisksMountConfig,
        fields: dict[str, Any],
    ) -> None:
        clones = [
            device(disk, "disk", device(f"{disk}1", "part", **fields))
            for disk in ("/dev/sda", "/dev/sdb")
        ]

        result = _run(tmp_path, mount, run=host(*clones))

        assert result.exit_code == 1
        assert "a copy of the other: /dev/sda1, /dev/sdb1" in result.stdout

    def test_the_devices_of_a_btrfs_filesystem_are_no_clones(
        self,
        tmp_path: Path,
    ) -> None:
        devices = [
            device(
                disk,
                "disk",
                device(f"{disk}1", "part", partuuid=own, uuid=PLAIN, fstype="btrfs"),
            )
            for disk, own in (("/dev/sda", LOCKED), ("/dev/sdb", UNLOCKED))
        ]

        result = _run(
            tmp_path,
            UdisksMountConfig(device_uuid=PLAIN),
            run=host(*devices),
        )

        assert result.exit_code == 0


class TestTheUuidIsNotThere:
    @pytest.mark.parametrize(
        ("disk", "holds"),
        [
            ("usb-E", "nothing that nbkp recognizes"),
            ("usb-A", f"/dev/sda1 (crypto_LUKS {LOCKED} crypt-a)"),
        ],
    )
    def test_another_drive_is_a_mismatch(
        self,
        tmp_path: Path,
        disk: str,
        holds: str,
    ) -> None:
        drive = DriveConfig(disk=f"/dev/disk/by-id/{disk}")
        mount = UdisksMountConfig(device_uuid=OTHER[:-1] + "6", drive=drive)

        result = _run(tmp_path, mount)

        assert result.exit_code == 1
        assert f"but the disk holds {holds}" in result.stdout

    @pytest.mark.parametrize(
        "drive",
        [None, DriveConfig(disk="/dev/disk/by-id/usb-Z")],
    )
    def test_no_drive_is_not_a_failure(
        self,
        tmp_path: Path,
        drive: DriveConfig | None,
    ) -> None:
        mount = UdisksMountConfig(device_uuid=OTHER[:-1] + "6", drive=drive)

        result = _run(tmp_path, mount)

        assert result.exit_code == 0
        assert "not checked: it is not attached" in result.stdout


IMAGE = "/srv/i.img"


def _image_host(*devices: object, loop: str = "/dev/loop0") -> FakeCommandRunner:
    """Return a host with *devices*, on which *loop* is the disk image IMAGE."""
    return host(*devices).on("sh", "-c", returns=completed(stdout=f"{loop}\n"))


class TestADiskImage:
    def test_one_that_matches(self, tmp_path: Path) -> None:
        inside = device("/dev/mapper/i", "crypt", fstype="ext4", uuid=OTHER)
        loop = device(
            "/dev/loop0",
            "loop",
            inside,
            fstype="crypto_LUKS",
            uuid=LOCKED,
        )
        drive = DriveConfig(filesystem="ext4")
        mount = UdisksMountConfig(
            device_uuid=LOCKED,
            image=IMAGE,
            encryption=LUKS,
            drive=drive,
        )

        result = _run(tmp_path, mount, "-o", "json", run=_image_host(loop))

        assert _outcomes(result) == dict.fromkeys(
            ("image", "device-uuid", "encryption", "filesystem"),
            "ok",
        )

    def test_one_that_holds_something_else(self, tmp_path: Path) -> None:
        loop = device("/dev/loop0", "loop", fstype="ext4", uuid=OTHER)
        # The drive that the image was once made from has the UUID.
        drive = device("/dev/sda", "disk", fstype="ext4", uuid=PLAIN)
        mount = UdisksMountConfig(device_uuid=PLAIN, image=IMAGE)

        result = _run(tmp_path, mount, run=_image_host(drive, loop))

        assert result.exit_code == 1
        assert f"/dev/loop0 (ext4 {OTHER})" in result.stdout

    def test_a_copy_of_it_that_is_attached_too(self, tmp_path: Path) -> None:
        loops = [
            device(f"/dev/loop{n}", "loop", fstype="crypto_LUKS", uuid=LOCKED)
            for n in (0, 1)
        ]
        mount = UdisksMountConfig(device_uuid=LOCKED, image=IMAGE, encryption=LUKS)

        result = _run(tmp_path, mount, run=_image_host(*loops))

        assert result.exit_code == 1
        assert "a copy of the other: /dev/loop0, /dev/loop1" in result.stdout

    def test_one_without_a_uuid(self, tmp_path: Path) -> None:
        """LVM can be all that an image holds."""
        inside = device("/dev/mapper/vg-one", "lvm", fstype="ext4")
        loop = device("/dev/loop0", "loop", inside, fstype="LVM2_member")
        mount = UdisksMountConfig(
            image=IMAGE,
            logical_volume="vg/one",
            drive=DriveConfig(filesystem="ext4"),
        )

        result = _run(tmp_path, mount, "-o", "json", run=_image_host(loop))

        assert _outcomes(result) == dict.fromkeys(
            ("image", "encryption", "filesystem"),
            "ok",
        )


class TestNotCompared:
    @pytest.mark.parametrize(
        ("mount", "response", "exit_code", "message"),
        [
            (
                UdisksMountConfig(device_uuid=OTHER, image="/srv/i.img"),
                None,
                0,
                "it is not attached",
            ),
            (
                UdisksMountConfig(device_uuid=OTHER),
                completed(1, stderr="boom"),
                1,
                "lsblk failed (exit 1): boom",
            ),
            (
                UdisksMountConfig(device_uuid=OTHER),
                FileNotFoundError(2, "No such file", "lsblk"),
                1,
                "lsblk not installed",
            ),
            (UdisksMountConfig(device_uuid=OTHER), OSError("down"), 0, "unreachable"),
        ],
    )
    def test_says_why(
        self,
        tmp_path: Path,
        mount: UdisksMountConfig | ApfsMountConfig,
        response: subprocess.CompletedProcess[str] | Exception | None,
        exit_code: int,
        message: str,
    ) -> None:
        run = (
            FakeCommandRunner().on("lsblk", returns=response)
            if response is not None
            else host()
        )

        result = _run(tmp_path, mount, run=run)

        assert result.exit_code == exit_code, result.output
        assert message in result.stdout
