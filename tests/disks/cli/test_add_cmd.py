"""Tests for `disks add`, and the disks `disks status` shows: from one to a volume."""

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    DISKS_FILE,
    FRAGMENT_DIRS,
    SyncsFile,
    UdisksMountConfig,
    VolumeSlug,
    load_config,
    load_config_files,
)
from nbkp.mountengine.udisks.drive_layout import creation_problem
from tests.disks.cli.drives import LOCKED, PLAIN, VERACRYPT, device, luks
from tests.fakes import FakeCommandRunner, completed, fake_runtime
from tests.fixtures.cli import runner, strip_panel

_CONFIG = """\
# My hosts.
ssh-endpoints:
  pi:
    host: 192.0.2.1
    user: ann

volumes:
  # The one in the drawer.
  drawer:
    type: remote
    ssh-endpoint: pi
    mount:
      device-uuid: 44444444-4444-4444-8444-444444444444 # plain

# The end.
"""
_ESP = device("/dev/sda1", "part", fstype="vfat", label="EFI", partlabel="EFI System")


def _host(*devices: object) -> FakeCommandRunner:
    """Return a host with *devices*, each disk with a lasting name after its path."""
    fake = FakeCommandRunner().on(
        "lsblk",
        returns=completed(stdout=json.dumps({"blockdevices": devices})),
    )
    for name in ("sda", "sdb", "sdc"):
        links = f"disk/by-id/wwn-0x5 disk/by-id/usb-{name} disk/by-path/x"
        fake.on(
            *("udevadm", "info", "--query=symlink", f"--name=/dev/{name}"),
            returns=completed(stdout=links),
        )
    return fake


def _run(tmp_path: Path, run: FakeCommandRunner, *args: str) -> Result:
    (tmp_path / DISKS_FILE).write_text(_CONFIG)
    return runner.invoke(
        app,
        ["disks", *args, "--host", "pi", "-c", str(tmp_path)],
        obj=fake_runtime(run=run, platform="darwin"),
    )


_LUKS_DISK = device(
    "/dev/sda",
    "disk",
    _ESP,
    luks("/dev/sda2", LOCKED, label="a-luks", partlabel="a-part"),
    size=8_001_563_222_016,
)
_BLANK = device("/dev/sda", "disk", size=1)


def _unused(result: Result) -> list[str]:
    """Return the lines on the disks that no volume uses."""
    lines = result.stdout.splitlines()
    title = "Disks that no volume of the config uses:"
    return lines[lines.index(title) + 1 :] if title in lines else []


def test_shows_each_disk_that_no_volume_uses_and_what_it_holds(tmp_path: Path) -> None:
    system = device("/dev/sdc1", "part", fstype="ext4", mountpoint="/")
    run = _host(
        _LUKS_DISK,
        device("/dev/sdb", "disk", fstype="ext4", uuid=PLAIN, label="b", size=500),
        device("/dev/sdc", "disk", system, size=32_000_000_000),
        device("/dev/loop0", "loop", size=5),
    )

    result = _run(tmp_path, run, "status")

    assert result.exit_code == 0, result.output
    assert _unused(result) == [
        "pi",
        "  usb-sda (/dev/sda, 8 TB)",
        "    /dev/sda1: vfat, label EFI, partition EFI System",
        "    /dev/sda2: crypto_LUKS, label a-luks, partition a-part",
        "  usb-sdc (/dev/sdc, 32 GB)",
        "    the system of this host",
    ]


def test_shows_a_disk_that_holds_more_than_the_volumes_of_the_config(
    tmp_path: Path,
) -> None:
    used = device("/dev/sda1", "part", fstype="ext4", uuid=PLAIN)
    more = device("/dev/sda2", "part", fstype="ext4", uuid=VERACRYPT)

    result = _run(
        tmp_path,
        _host(device("/dev/sda", "disk", used, more, size=1)),
        "status",
    )

    assert _unused(result) == [
        "pi",
        "  usb-sda (/dev/sda, 1 B)",
        "    /dev/sda1: ext4 → drawer",
        "    /dev/sda2: ext4",
    ]


def test_a_container_does_not_show_the_disks_it_has_no_device_for(
    tmp_path: Path,
) -> None:
    """Regression: udevadm does not know such a disk, and the host was unreadable."""
    missing = "/dev/vda"
    run = (
        _host(device(missing, "disk", size=1), _BLANK)
        .on("test", "-e", missing, returns=completed(1))
        .on(
            *("udevadm", "info", "--query=symlink", f"--name={missing}"),
            returns=completed(1, stderr="No such device"),
        )
    )

    result = _run(tmp_path, run, "status")

    assert result.exit_code == 0, result.output
    assert _unused(result) == [
        "pi",
        "  usb-sda (/dev/sda, 1 B)",
        "    nothing that nbkp recognizes",
    ]


def test_says_so_when_every_disk_has_a_volume(tmp_path: Path) -> None:
    run = _host(device("/dev/sdb", "disk", fstype="ext4", uuid=PLAIN))

    assert _unused(_run(tmp_path, run, "status")) == ["pi", "  none"]


def test_json_has_every_disk_also_those_in_use(tmp_path: Path) -> None:
    run = _host(device("/dev/sdb", "disk", fstype="ext4", uuid=PLAIN))

    result = _run(tmp_path, run, "status", "-o", "json")

    answer = json.loads(result.stdout)
    assert [entry["volume"] for entry in answer["volumes"]] == ["drawer"]
    [host] = answer["hosts"]
    [disk] = host["disks"]
    assert disk["contents"][0]["volumes"] == ["drawer"]


def test_an_existing_drive_is_described_as_it_is(tmp_path: Path) -> None:
    args = ("add", "archive", "--disk", "usb-sda")

    result = _run(tmp_path, _host(_LUKS_DISK), *args)

    assert result.exit_code == 0, result.output
    entry, notes = result.stdout.split("\n\n", 1)
    assert yaml.safe_load(entry) == {
        "archive": {
            "type": "remote",
            "ssh-endpoint": "pi",
            "mount": {
                "engine": "udisks",
                "device-uuid": LOCKED,
                "encryption": {"type": "luks", "passphrase-id": "archive"},
                "drive": {
                    "disk": "/dev/disk/by-id/usb-sda",
                    "partition-label": "a-part",
                    "encryption-label": "a-luks",
                },
            },
        },
    }
    assert "as it is locked" in notes
    assert "add --write" in notes
    assert (tmp_path / DISKS_FILE).read_text() == _CONFIG


def _added(tmp_path: Path, name: str) -> Path:
    return tmp_path.resolve() / FRAGMENT_DIRS[DISKS_FILE] / f"{name}.yaml"


def test_writes_the_volume_to_a_file_of_its_own(tmp_path: Path) -> None:
    args = ("add", "archive", "--disk", "usb-sda")

    shown = _run(tmp_path, _host(_LUKS_DISK), *args)
    result = _run(tmp_path, _host(_LUKS_DISK), *args, "--write")

    path = _added(tmp_path, "archive")
    assert f"To add it to {path}, a new file, add --write." in shown.stdout
    assert result.exit_code == 0, result.output
    assert f"Added archive to {path} (new file)." in result.stdout
    assert (tmp_path / DISKS_FILE).read_text() == _CONFIG
    assert [*yaml.safe_load(path.read_text())] == ["volumes"]
    loaded = load_config_files(tmp_path, syncs=SyncsFile.IGNORED)
    archive = VolumeSlug("archive")
    assert loaded.config.volumes[archive].mount is not None
    assert loaded.volume_paths[archive].resolve() == path


def test_never_replaces_a_file(tmp_path: Path) -> None:
    path = _added(tmp_path, "archive")
    path.parent.mkdir()
    path.write_text("# Mine.\n")

    args = ("add", "archive", "--disk", "usb-sda", "--write", "-o", "json")
    result = _run(tmp_path, _host(_LUKS_DISK), *args)

    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["reason"] == "write-failed"
    assert path.read_text() == "# Mine.\n"


def test_describes_exfat_without_a_partition_by_its_short_id(tmp_path: Path) -> None:
    stick = device("/dev/sda", "disk", fstype="exfat", uuid="1234-ABCD", label="s")

    result = _run(
        tmp_path,
        _host(stick),
        *("add", "stick", "--disk", "usb-sda", "--write"),
    )

    assert result.exit_code == 0, result.output
    config = load_config(tmp_path, syncs=SyncsFile.IGNORED)
    mount = config.volumes[VolumeSlug("stick")].mount
    assert isinstance(mount, UdisksMountConfig)
    assert mount.device_uuid == "1234-ABCD"
    assert mount.drive is not None
    assert mount.drive.filesystem == "exfat"


def test_a_name_that_is_taken_says_by_which_file(tmp_path: Path) -> None:
    args = ("--disk", "usb-sda", "--write")
    _run(tmp_path, _host(_LUKS_DISK), "add", "archive", *args)

    result = _run(tmp_path, _host(_BLANK), "add", "archive", *args)

    assert result.exit_code == 2
    # The panel wraps the path.
    said = strip_panel(result.stderr).replace(" ", "")
    assert str(_added(tmp_path, "archive")) in said


@pytest.mark.parametrize("filesystem", ["btrfs", "ext4", "xfs", "exfat"])
@pytest.mark.parametrize("encryption", ["--encryption", "--no-encryption"])
def test_a_blank_disk_becomes_a_drive_that_can_be_created(
    tmp_path: Path,
    filesystem: str,
    encryption: str,
) -> None:
    name = VolumeSlug("a-rather-long-name-of-a-drive-to-archive")
    args = ("add", name, "--disk", "/dev/sda", "--filesystem", filesystem, encryption)

    result = _run(tmp_path, _host(_BLANK), *args, "--write", "-o", "json")

    assert result.exit_code == 0, result.output
    answer = json.loads(result.stdout)
    assert answer["status"] == "new"
    assert answer["file"] == str(_added(tmp_path, name))
    assert answer["written"]
    mount = load_config(tmp_path, syncs=SyncsFile.IGNORED).volumes[name].mount
    assert mount is not None
    assert mount.engine == "udisks"
    assert mount.drive is not None
    assert mount.drive.disk == "/dev/disk/by-id/usb-sda"
    assert creation_problem(mount) is None


def test_a_disk_that_holds_something_is_only_erased_when_told(tmp_path: Path) -> None:
    args = ("add", "archive", "--disk", "usb-sda", "--new", "-o", "human")

    result = _run(tmp_path, _host(_LUKS_DISK), *args)

    assert result.exit_code == 0, result.output
    assert LOCKED not in result.stdout.split("\n\n", 1)[0]
    assert "create-script --destroy-data archive" in result.stdout


@pytest.mark.parametrize(
    ("disk", "devices", "said"),
    [
        ("usb-other", (_BLANK,), "no such disk"),
        (
            "usb-sda",
            (device("/dev/sda", "disk", fstype="ext4", mountpoint="/"),),
            "runs from this disk",
        ),
        (
            "usb-sda",
            (device("/dev/sda", "disk", fstype="ext4", uuid=PLAIN),),
            "the drive of drawer already",
        ),
        ("/dev/sdz", (device("/dev/sdz", "disk"),), "no name in /dev/disk/by-id"),
        (
            "usb-sda",
            (
                device(
                    "/dev/sda",
                    "disk",
                    luks("/dev/sda1", LOCKED),
                    device("/dev/sda2", "part", fstype="ext4", uuid=VERACRYPT),
                ),
            ),
            "several volumes",
        ),
        (
            "usb-sda",
            (device("/dev/sda", "disk", device("/dev/sda1", "part")),),
            "VeraCrypt",
        ),
    ],
)
def test_says_why_a_disk_cannot_be_described(
    tmp_path: Path,
    disk: str,
    devices: tuple[object, ...],
    said: str,
) -> None:
    args = ("add", "archive", "--disk", disk, "--write")

    result = _run(tmp_path, _host(*devices), *args)

    assert result.exit_code == 1
    assert said in result.stderr
    assert [path.name for path in tmp_path.iterdir()] == [DISKS_FILE]


@pytest.mark.parametrize(
    ("name", "said"),
    [("drawer", "already"), ("My_Drive", "lowercase")],
)
def test_refuses_a_name_that_cannot_be(tmp_path: Path, name: str, said: str) -> None:
    result = _run(tmp_path, _host(_BLANK), "add", name, "--disk", "usb-sda")

    assert result.exit_code == 2
    assert said in result.stderr


def test_asks_for_the_host_when_there_are_several(tmp_path: Path) -> None:
    (tmp_path / DISKS_FILE).write_text(_CONFIG)

    result = runner.invoke(
        app,
        ["disks", "add", "archive", "--disk", "usb-sda", "-c", str(tmp_path)],
        obj=fake_runtime(run=_host(_BLANK), platform="darwin"),
    )

    assert result.exit_code == 2
    assert "localhost, pi" in strip_panel(result.stderr)


def test_a_host_that_cannot_be_read_is_reported(tmp_path: Path) -> None:
    run = FakeCommandRunner().on("lsblk", returns=completed(1, stderr="no"))

    shown = _run(tmp_path, run, "status")
    added = _run(tmp_path, run, "add", "archive", "--disk", "usb-sda")

    assert (shown.exit_code, added.exit_code) == (0, 1)
    assert _unused(shown) == []
    _, unread = shown.stdout.split("Hosts whose disks could not be read:\n")
    assert unread.startswith("✗ pi (")
    assert "could not be read" in added.stderr
