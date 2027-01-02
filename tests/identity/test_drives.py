"""What `init` and `lock` show of the drive that each volume is on."""

import json
from subprocess import CompletedProcess

import pytest

from nbkp.config import RemoteVolume, SshEndpoint, Volume
from nbkp.remote.endpoints import ResolvedEndpoints
from tests.fakes import FakeCommandRunner, completed
from tests.fixtures.shell import run_shell
from tests.identity.places import PlacesSetup

# What lsblk has for every device.
_NOTHING = dict.fromkeys(
    ("fstype", "label", "uuid", "partlabel", "partuuid", "size", "model", "mountpoint"),
)
_DISK = {
    **_NOTHING,
    "name": "sdb",
    "path": "/dev/sdb",
    "type": "disk",
    "size": 2_000_398_934_016,
    "model": "Example T7 ",
}
_PARTITION = {
    **_NOTHING,
    "name": "sdb1",
    "path": "/dev/sdb1",
    "type": "part",
    "fstype": "crypto_LUKS",
    "partlabel": "backups",
}
_FILESYSTEM = {
    **_NOTHING,
    "name": "luks-1",
    "path": "/dev/mapper/luks-1",
    "type": "crypt",
    "fstype": "btrfs",
    "label": "usb",
    "uuid": "0b4f3a5e-5b1f-4a52-9c0e-0f6a7f0f5c11",
}
_LSBLK = json.dumps(
    {
        "blockdevices": [
            {**_DISK, "children": [{**_PARTITION, "children": [_FILESYSTEM]}]},
        ],
    },
)


class _Host:
    """
    Stands for a host whose folder ``usb`` is a drive.

    Mutable by necessity: it counts how often its disks are read.
    """

    def __init__(self) -> None:
        self.reads = 0
        self._probes = FakeCommandRunner()

    def __call__(
        self,
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> CompletedProcess[str]:
        if cmd[0] == "lsblk":
            self.reads += 1
            return completed(stdout=_LSBLK)
        if cmd[0] != "sh":
            return self._probes(cmd, volume, resolved_endpoints)
        done = run_shell(
            cmd,
            volume,
            resolved_endpoints,
            stdin=stdin,
            idempotent=idempotent,
        )
        if "df -Pk" not in cmd[2] or not cmd[-1].endswith("usb"):
            return done
        folders = done.stdout.splitlines()[2:]
        place = f"/dev/mapper/luks-1 {cmd[-1]}"
        return completed(stdout="\n".join([place, "1953125000 976562500", *folders]))


@pytest.fixture
def host(setup: PlacesSetup) -> _Host:
    setup.run = host = _Host()
    return host


def test_a_person_sees_what_tells_a_drive_from_another(
    setup: PlacesSetup,
    host: _Host,
) -> None:
    (setup.root / "usb" / "music").mkdir()

    shown = setup.init().stdout

    assert "on /dev/sdb (Example T7, 2 TB)" in shown
    assert (
        "btrfs, encrypted, label usb, UUID 0b4f3a5e-5b1f-4a52-9c0e-0f6a7f0f5c11,"
        " partition backups"
    ) in shown
    assert f"mounted at {setup.root / 'usb'}, 1 TB free of 2 TB" in shown
    assert "has the folders music" in shown
    assert "has the folders docs, photos" in shown
    assert host.reads == 1


def test_both_commands_show_it(setup: PlacesSetup, host: _Host) -> None:
    del host
    setup.init_all()

    assert "on /dev/sdb (Example T7, 2 TB)" in setup.record().stdout

    shown = json.loads(setup.record("-o", "json").stdout)
    [drive] = [v["drive"] for v in shown["volumes"] if v["volume"] == "usb"]
    assert [device["path"] for device in drive["devices"]] == [
        *("/dev/sdb", "/dev/sdb1", "/dev/mapper/luks-1"),
    ]
    assert drive["free"] == 1_000_000_000_000


def test_only_the_first_folders_are_named(setup: PlacesSetup, host: _Host) -> None:
    del host
    for name in "abcdefg":
        (setup.root / "usb" / name).mkdir()
    (setup.root / "usb" / "0-a-file").touch()

    assert "has the folders a, b, c, d, e, …" in setup.init().stdout


def test_a_drive_that_the_host_does_not_list_has_its_path_and_space(
    setup: PlacesSetup,
) -> None:
    """Such as a ZFS dataset, a network share, or without the tool that lists them."""
    shown = setup.init().stdout

    assert " free of " in shown
    assert "has no folder" in shown


def test_a_remote_host_lists_its_own_disks(setup: PlacesSetup, host: _Host) -> None:
    usb = RemoteVolume(slug="usb", ssh_endpoint="nas", path=str(setup.root / "usb"))
    setup.config = setup.config.model_copy(
        update={
            "ssh_endpoints": {"nas": SshEndpoint(slug="nas", host="nas.local")},
            "volumes": {**setup.config.volumes, usb.slug: usb},
        },
    )

    assert "on /dev/sdb (Example T7, 2 TB)" in setup.init().stdout
    assert host.reads == 2
