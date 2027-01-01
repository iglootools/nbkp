"""Tests for `disks create-script`. The script itself runs in the integration tests."""

import json
import re
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    Config,
    DriveConfig,
    LocalVolume,
    LuksEncryptionConfig,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
)
from nbkp.config.testkit import write_config
from tests.disks.cli.drives import (
    LOCKED,
    LUKS,
    OTHER,
    PLAIN,
    VERACRYPT,
    device,
    host,
)
from tests.fakes import FakeCommandRunner, completed, fake_runtime
from tests.fixtures.cli import runner

_NEW = "77777777-7777-4777-8777-777777777777"
_OTHER_NEW = "88888888-8888-4888-8888-888888888888"
_BLANK = "/dev/disk/by-id/usb-E"
_USED = "/dev/disk/by-id/usb-A"


def _mount(**fields: Any) -> UdisksMountConfig:  # noqa: ANN401 -- any field
    drive = {"disk": _BLANK, "filesystem": "ext4", **fields.pop("drive", {})}
    return UdisksMountConfig.model_validate(
        {"device_uuid": _NEW, "drive": DriveConfig(**drive), **fields},
    )


def _invoke(
    tmp_path: Path,
    config: Config,
    *args: str,
    run: FakeCommandRunner | None = None,
) -> Result:
    write_config(tmp_path, config)
    return runner.invoke(
        app,
        ["disks", "create-script", "-c", str(tmp_path), *args],
        obj=fake_runtime(run=run if run is not None else host()),
    )


def _run(
    tmp_path: Path,
    mount: UdisksMountConfig,
    *args: str,
    run: FakeCommandRunner | None = None,
) -> Result:
    volume = LocalVolume(slug="drive", mount=mount)
    return _invoke(tmp_path, Config(volumes={"drive": volume}), *args, run=run)


def test_says_what_the_script_does_and_does_nothing(tmp_path: Path) -> None:
    mount = _mount(
        encryption=LUKS,
        drive={
            "filesystem": "btrfs",
            "partition_label": "my drive",
            "encryption_label": "crypt-n",
            "filesystem_label": "data",
        },
    )
    run = host()

    result = _run(tmp_path, mount, run=run)

    assert result.exit_code == 0, result.output
    assert result.stderr.splitlines() == [
        "drive",
        f"  ✓ would ERASE {_BLANK}, which looks blank, then:",
        "    create one partition, named my drive",
        "    encrypt it with LUKS, named crypt-n",
        "    format it as btrfs, named data",
    ]
    assert {command[0] for command in run.commands} == {"udevadm", "lsblk", "readlink"}


def test_the_script_creates_the_drive_as_described(tmp_path: Path) -> None:
    mount = _mount(
        encryption=LUKS,
        drive={
            "filesystem": "btrfs",
            "partition_label": "it's mine",
            "encryption_label": "crypt-n",
            "filesystem_label": "data",
        },
    )

    result = _run(tmp_path, mount)

    assert result.exit_code == 0, result.output
    script = result.stdout
    assert script.startswith("#!/bin/sh\n")
    assert script.endswith("}\n\nmain\n")
    assert f"{_BLANK} keep \\\n        /dev/disk/by-uuid/{_NEW}; then" in script
    assert "--change-name='1:it'\"'\"'s mine'" in script
    assert f"--uuid={_NEW} --label=crypt-n --key-file=-" in script
    assert 'mkfs.btrfs -q -L data "/dev/mapper/$mapper"' in script
    assert 'give_to "/dev/mapper/$mapper" backup' in script
    assert "pbkdf2" not in script
    checked = subprocess.run(["sh", "-n"], input=script, text=True, check=False)
    assert checked.returncode == 0


@pytest.mark.parametrize(
    ("filesystem", "command"),
    [
        ("btrfs", f'mkfs.btrfs -q -U {_NEW} "$partition"'),
        ("ext4", f'mkfs.ext4 -q -U {_NEW} "$partition"'),
        ("xfs", f'mkfs.xfs -q -m uuid={_NEW} "$partition"'),
    ],
)
def test_a_plain_filesystem_gets_the_uuid(
    tmp_path: Path,
    filesystem: str,
    command: str,
) -> None:
    mount = _mount(drive={"filesystem": filesystem})

    script = _run(tmp_path, mount).stdout

    assert command in script
    assert "luksFormat --batch" not in script


def test_exfat_gets_the_uuid_of_its_partition_and_no_owner(tmp_path: Path) -> None:
    mount = _mount(
        device_uuid=None,
        partition_uuid=_NEW,
        drive={"filesystem": "exfat"},
    )

    script = _run(tmp_path, mount).stdout

    assert f"--typecode=1:0700 --partition-guid=1:{_NEW}" in script
    # The config gives it no name.
    assert "    finish \\\n        --change-name=1:nbkp\n" in script
    assert f"/dev/disk/by-partuuid/{_NEW}" in script
    assert "    give_to " not in script.split("create_1() {")[1]
    assert "tune.exfat" not in script


def test_exfat_gets_the_short_id_of_the_config(tmp_path: Path) -> None:
    mount = _mount(device_uuid="1234-abcd", drive={"filesystem": "exfat"})

    script = _run(tmp_path, mount).stdout

    made = '    mkfs.exfat "$partition"\n    tune.exfat -I 0x1234ABCD "$partition"\n'
    assert made in script
    assert "mkfs.exfat" in script.split("for tool in")[1].split(";")[0]
    assert "tune.exfat" in script.split("for tool in")[1].split(";")[0]
    # As udev spells it: the script looks for this link, whose case matters.
    assert "/dev/disk/by-uuid/1234-ABCD" in script


def test_a_weak_key_derivation_shows_a_warning(tmp_path: Path) -> None:
    mount = _mount(
        encryption=LuksEncryptionConfig(passphrase_id="p", weak_key_derivation=True),
    )

    assert "easy to guess" in _run(tmp_path, mount).stderr
    script = _run(tmp_path, mount).stdout
    assert "--pbkdf=pbkdf2 --pbkdf-force-iterations=1000" in script


def test_a_disk_that_holds_something_is_not_erased_unless_told(tmp_path: Path) -> None:
    mount = _mount(drive={"disk": _USED})

    refused = _run(tmp_path, mount)

    assert refused.exit_code == 1
    assert refused.stdout == ""
    assert "If all of it can go, add --destroy-data drive" in refused.stderr

    told = _run(tmp_path, mount, "--destroy-data", "drive")

    assert told.exit_code == 0, told.output
    assert f"{_USED} destroy \\\n" in told.stdout


@pytest.mark.parametrize("args", [(), ("--destroy-data", "drive")])
def test_a_drive_that_is_not_finished_is_started_over(
    tmp_path: Path,
    args: tuple[str, ...],
) -> None:
    """It is found by its UUID already, and holds nothing yet."""
    part = device(
        "/dev/sde1",
        "part",
        fstype="crypto_LUKS",
        uuid=_NEW,
        partlabel="nbkp-unfinished",
    )
    run = host(device("/dev/sde", "disk", part))
    mount = _mount(encryption=LUKS)

    human = _run(tmp_path, mount, *args, run=run)
    as_json = _run(tmp_path, mount, "-o", "json", *args, run=run)

    assert human.exit_code == 0, human.output
    assert f"would ERASE {_BLANK} and start over:" in human.stderr
    answer = json.loads(as_json.stdout)
    assert [v["status"] for v in answer["volumes"]] == ["unfinished"]
    assert len(answer["scripts"]) == 1


@pytest.mark.parametrize(
    ("mount", "status", "said"),
    [
        (_mount(device_uuid=PLAIN), "exists", "already there"),
        (
            _mount(drive={"disk": "/dev/disk/by-id/usb-Z"}),
            "not-attached",
            "is not attached",
        ),
        (
            _mount(device_uuid=None),
            "incomplete",
            "choose the UUID it will have, such as `device-uuid: ",
        ),
        (
            UdisksMountConfig(
                device_uuid=_NEW,
                drive=DriveConfig(filesystem="ext4"),
            ),
            "incomplete",
            "which disk to use",
        ),
        (
            UdisksMountConfig(device_uuid=_NEW, drive=DriveConfig(disk=_BLANK)),
            "incomplete",
            "how to format it",
        ),
        (_mount(drive={"filesystem": "ntfs"}), "incomplete", "cannot format"),
        (_mount(drive={"filesystem": "exfat"}), "incomplete", "partition-uuid: "),
        (
            _mount(drive={"filesystem_label": "seventeen letters"}),
            "incomplete",
            "is longer than 16 bytes",
        ),
        (
            _mount(
                encryption=LUKS,
                volume_uuid=OTHER,
                drive={"filesystem": "exfat"},
            ),
            "incomplete",
            "choose another filesystem",
        ),
        (
            _mount(device_uuid=None, partition_uuid="1234abcd-01"),
            "incomplete",
            "a partition of an MBR disk",
        ),
    ],
)
def test_says_why_a_drive_is_not_created(
    tmp_path: Path,
    mount: UdisksMountConfig,
    status: str,
    said: str,
) -> None:
    human = _run(tmp_path, mount)
    as_json = _run(tmp_path, mount, "-o", "json")

    assert said in human.stderr
    assert human.exit_code == as_json.exit_code == int(status != "exists")
    answer = json.loads(as_json.stdout)
    assert [v["status"] for v in answer["volumes"]] == [status]
    assert answer["scripts"] == []


def _on_one_disk(**mounts: UdisksMountConfig) -> Config:
    return Config(
        volumes={slug: LocalVolume(slug=slug, mount=m) for slug, m in mounts.items()},
    )


def _created(tmp_path: Path, config: Config, *args: str) -> str:
    """Return what the script does to the disk, after checking that it can be read."""
    result = _invoke(tmp_path, config, *args)
    assert result.exit_code == 0, result.output
    checked = subprocess.run(["sh", "-n"], input=result.stdout, text=True, check=False)
    assert checked.returncode == 0
    return result.stdout.split("create_1() {")[1].split("\n}\n")[0]


def test_several_volumes_share_a_disk(tmp_path: Path) -> None:
    config = _on_one_disk(
        rest=_mount(device_uuid=_OTHER_NEW, encryption=LUKS),
        first=_mount(drive={"size": "2GiB"}),
    )

    created = _created(tmp_path, config)

    # What has a size comes first, and the passphrase before anything is erased.
    assert "--new=1:0:+2048M" in created
    assert "--new=2:0:0" in created
    assert f'mkfs.ext4 -q -U {_NEW} "$partition"' in created
    assert created.index("read_passphrase rest") < created.index("    partition ")
    assert "    confirm 'first rest' " in created


def test_an_encrypted_partition_holds_logical_volumes(tmp_path: Path) -> None:
    config = _on_one_disk(
        docs=_mount(encryption=LUKS, logical_volume="vg/my-docs"),
        photos=_mount(
            encryption=LUKS,
            logical_volume="vg/photos",
            drive={"size": "1GiB"},
        ),
    )

    created = _created(tmp_path, config)

    assert "--new=1:0:0" in created
    assert "--size 1024m" in created
    assert created.index("--name photos") < created.index("--extents 100%FREE")
    assert "mkfs.ext4 -q /dev/mapper/vg-my--docs" in created


def test_an_encrypted_partition_holds_partitions(tmp_path: Path) -> None:
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    config = _on_one_disk(
        a=_mount(encryption=LUKS, volume_uuid=first, drive={"size": "1GiB"}),
        b=_mount(encryption=LUKS, volume_uuid=second),
    )

    created = _created(tmp_path, config)

    assert f'mkfs.ext4 -q -U {first} "${{loop}}p1"' in created
    assert f'mkfs.ext4 -q -U {second} "${{loop}}p2"' in created


def test_veracrypt_creates_its_volume(tmp_path: Path) -> None:
    mount = _mount(
        device_uuid=None,
        partition_uuid=_NEW,
        encryption=VeraCryptEncryptionConfig(passphrase_id="p", pim=20),
    )

    created = _created(tmp_path, _on_one_disk(drive=mount))

    assert "--pim=20" in created
    assert "--veracrypt-pim=20" in created


@pytest.mark.parametrize(
    ("other", "args", "said"),
    [
        ({}, (), "only one of a, b can take what is left"),
        ({"drive": {"size": "1GiB"}}, ("--volume", "a"), "is also the disk of b"),
        ({"drive": {"filesystem": "ntfs"}}, (), "b, on the same disk, cannot be"),
        (
            {"device_uuid": _NEW, "logical_volume": "vg/b", "encryption": LUKS},
            (),
            "are in the same partition",
        ),
        ({"device_uuid": PLAIN}, (), "already holds b"),
    ],
)
def test_a_disk_is_created_as_a_whole(
    tmp_path: Path,
    other: dict[str, Any],
    args: tuple[str, ...],
    said: str,
) -> None:
    b = _mount(**{"device_uuid": _OTHER_NEW, **other})
    result = _invoke(tmp_path, _on_one_disk(a=_mount(), b=b), *args)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert said in result.stderr


def test_all_the_volumes_of_a_disk_have_to_be_given_up(tmp_path: Path) -> None:
    config = _on_one_disk(
        a=_mount(drive={"disk": _USED}),
        b=_mount(device_uuid=_OTHER_NEW, drive={"disk": _USED, "size": "1GiB"}),
    )

    refused = _invoke(tmp_path, config, "--destroy-data", "a")
    told = _invoke(tmp_path, config, "--destroy-data", "a", "--destroy-data", "b")

    assert refused.exit_code == 1
    assert "add --destroy-data a --destroy-data b" in refused.stderr
    assert told.exit_code == 0, told.output


def test_a_host_that_cannot_be_read_blocks(tmp_path: Path) -> None:
    run = FakeCommandRunner().on("lsblk", returns=completed(1, stderr="broken"))

    result = _run(tmp_path, _mount(), run=run)

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "broken" in result.stderr


_IMAGE = "/srv/images/it's mine.img"


def _image(**fields: Any) -> UdisksMountConfig:  # noqa: ANN401 -- any field
    drive = {"filesystem": "ext4", "size": "1GiB", **fields.pop("drive", {})}
    return UdisksMountConfig.model_validate(
        {"image": _IMAGE, "device_uuid": _NEW, "drive": drive, **fields},
    )


def _files(*there: str) -> FakeCommandRunner:
    """Return a host that has only these files and folders."""
    run = host()
    for path in there:
        for option in ("-e", "-d"):
            run.on("test", option, path, returns=completed())
    return run.on("test", returns=completed(1))


def test_an_image_is_created_without_a_partition(tmp_path: Path) -> None:
    config = _on_one_disk(docs=_image(encryption=LUKS))

    result = _invoke(tmp_path, config, run=_files("/srv/images"))

    assert result.exit_code == 0, result.output
    assert result.stderr.splitlines()[:5] == [
        "docs",
        f"  ✓ would create the image {_IMAGE}, then:",
        "    make it large enough for 1GiB",
        "    encrypt it with LUKS",
        "    format it as ext4",
    ]
    created = result.stdout.split("create_1() {")[1].split("\n}\n")[0]
    assert "start_image '/srv/images/it'\"'\"'s mine.img' 1024" in created
    # Nothing is erased, so nothing is confirmed.
    assert "    confirm " not in created
    assert "    partition " not in created
    checked = subprocess.run(["sh", "-n"], input=result.stdout, text=True, check=False)
    assert checked.returncode == 0


def test_the_volumes_of_an_image_are_partitions_of_it(tmp_path: Path) -> None:
    config = _on_one_disk(docs=_image(), photos=_image(device_uuid=_OTHER_NEW))

    result = _invoke(tmp_path, config, run=_files("/srv/images"))

    assert result.exit_code == 0, result.output
    # More than both, for the partition tables.
    assert " 2112\n" in result.stdout
    assert '    partition "$disk" ' in result.stdout


@pytest.mark.parametrize(
    ("mount", "there", "status", "said"),
    [
        (_image(), ("/srv/images", _IMAGE), "exists", "already there"),
        (_image(), (), "not-attached", "there is no folder /srv/images"),
        (_image(drive={"size": None}), ("/srv/images",), "incomplete", "`size: "),
        (
            _image(drive={"filesystem": "exfat"}),
            ("/srv/images",),
            "incomplete",
            "a short ID instead of a full UUID: choose it, such as `device-uuid: ",
        ),
        (
            _image(encryption=LUKS, logical_volume="vg/a", drive={"size": None}),
            ("/srv/images",),
            "incomplete",
            "`size: ",
        ),
    ],
)
def test_says_why_an_image_is_not_created(
    tmp_path: Path,
    mount: UdisksMountConfig,
    there: tuple[str, ...],
    status: str,
    said: str,
) -> None:
    config = _on_one_disk(docs=mount)

    human = _invoke(tmp_path, config, run=_files(*there))
    as_json = _invoke(tmp_path, config, "-o", "json", run=_files(*there))

    assert said in human.stderr
    assert human.exit_code == as_json.exit_code == int(status != "exists")
    answer = json.loads(as_json.stdout)
    assert [v["status"] for v in answer["volumes"]] == [status]
    assert answer["scripts"] == []


def test_an_image_that_is_not_finished_is_started_over(tmp_path: Path) -> None:
    run = _files("/srv/images", f"{_IMAGE}.nbkp-new")

    result = _invoke(tmp_path, _on_one_disk(docs=_image()), run=run)

    assert result.exit_code == 0, result.output
    assert f"It would start {_IMAGE} over:" in result.stderr


def test_an_image_is_never_erased(tmp_path: Path) -> None:
    run = _files("/srv/images", _IMAGE)
    config = _on_one_disk(docs=_image())

    result = _invoke(tmp_path, config, "--destroy-data", "docs", run=run)

    assert "already there" in result.stderr
    assert result.stdout == ""


def test_an_image_is_created_as_a_whole(tmp_path: Path) -> None:
    config = _on_one_disk(docs=_image(), photos=_image(device_uuid=_OTHER_NEW))

    result = _invoke(tmp_path, config, "--volume", "docs", run=_files("/srv/images"))

    assert result.exit_code == 1
    assert "also holds photos" in result.stderr


def test_an_image_on_a_host_that_does_not_answer_blocks(tmp_path: Path) -> None:
    run = host().on("test", returns=completed(255, stderr="Connection refused"))

    result = _invoke(tmp_path, _on_one_disk(docs=_image()), run=run)

    assert result.exit_code == 1
    assert "Connection refused" in result.stderr


def _two_hosts() -> Config:
    nas = SshEndpoint(slug="nas", host="nas", user="bob")
    return Config(
        ssh_endpoints={"nas": nas},
        volumes={
            "here": LocalVolume(slug="here", mount=_mount()),
            "there": RemoteVolume(
                slug="there",
                ssh_endpoint="nas",
                mount=_mount(device_uuid=OTHER),
            ),
        },
    )


def _blank_hosts() -> FakeCommandRunner:
    return host(device("/dev/sde", "disk"))


def test_a_script_is_for_one_host(tmp_path: Path) -> None:
    result = _invoke(tmp_path, _two_hosts(), run=_blank_hosts())

    assert result.exit_code == 2
    assert "only the script of one host fits" in result.stderr


def test_copies_the_script_to_each_host(tmp_path: Path) -> None:
    run = _blank_hosts()

    result = _invoke(tmp_path, _two_hosts(), "--copy", run=run)

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        "sudo sh ~/nbkp-create-drives.sh",
        "ssh -t bob@nas 'sudo sh nbkp-create-drives.sh'",
    ]
    scripts = [call.stdin for call in run.calls if call.cmd[0] == "sh"]
    # Each drive belongs to the user that nbkp writes there as.
    assert [
        next(line for line in str(s).splitlines() if line.startswith("    id "))
        for s in scripts
    ] == ["    id backup >/dev/null", "    id bob >/dev/null"]


def test_a_failed_copy_is_reported(tmp_path: Path) -> None:
    run = _blank_hosts().on("sh", returns=completed(1, stderr="No space left"))
    args = ("--volume", "there", "--copy")

    human = _invoke(tmp_path, _two_hosts(), *args, run=run)
    as_json = _invoke(tmp_path, _two_hosts(), *args, "-o", "json", run=run)

    assert human.exit_code == as_json.exit_code == 1
    assert "copy the script to nas: No space left" in human.stderr
    assert json.loads(as_json.stdout)["error"]["reason"] == "copy-failed"


def test_a_script_goes_one_way(tmp_path: Path) -> None:
    assert _run(tmp_path, _mount(), "--clipboard", "--copy").exit_code == 2


def test_the_drives_that_are_there_stay_out_of_the_script(tmp_path: Path) -> None:
    config = Config(
        volumes={
            "old": LocalVolume(
                slug="old",
                mount=UdisksMountConfig(device_uuid=LOCKED, encryption=LUKS),
            ),
            "new": LocalVolume(slug="new", mount=_mount()),
        },
    )

    result = _invoke(tmp_path, config)

    assert result.exit_code == 0, result.output
    assert LOCKED not in result.stdout
    assert VERACRYPT not in result.stdout
    assert _NEW in result.stdout


def test_the_documents_name_every_program_of_the_script(tmp_path: Path) -> None:
    filesystems = ("btrfs", "ext4", "xfs", "exfat")
    config = _on_one_disk(
        **{
            f"on-{name}": _mount(
                device_uuid=None if name == "exfat" else str(uuid.uuid4()),
                partition_uuid=str(uuid.uuid4()) if name == "exfat" else None,
                drive={"filesystem": name, "size": "10GiB"},
            )
            for name in filesystems
        },
        logical=_mount(encryption=LUKS, logical_volume="group/logical"),
        image=_image(device_uuid=str(uuid.uuid4())),
    )
    result = _invoke(tmp_path, config, run=_files("/srv/images"))
    assert result.exit_code == 0, result.output
    [tools] = re.findall(r"for tool in (.*); do", result.stdout)
    document = (Path(__file__).parents[3] / "docs/internals.md").read_text()
    section = document.partition("\n### Scripts for drives\n")[2].partition("\n### ")[0]

    named = {part.split()[0] for part in re.findall(r"`([^`]+)`", section)}

    assert set(tools.split()) - named == set()
