"""What lsblk printed of real drives, for the commands that read them."""

import json
from typing import Any

from nbkp.config import LuksEncryptionConfig
from tests.fakes import FakeCommandRunner, completed

LUKS = LuksEncryptionConfig(passphrase_id="p")
LOCKED = "11111111-1111-4111-8111-111111111111"
UNLOCKED = "22222222-2222-4222-8222-222222222222"
LVM = "33333333-3333-4333-8333-333333333333"
PLAIN = "44444444-4444-4444-8444-444444444444"
OTHER = "55555555-5555-4555-8555-555555555555"
VERACRYPT = "66666666-6666-4666-8666-666666666666"


def device(
    path: str,
    kind: str,
    *children: object,
    size: int | None = None,
    **fields: str,
) -> dict[str, Any]:
    """Return a device as lsblk prints it, with what is on it."""
    columns = (
        *("fstype", "uuid", "label", "partlabel", "partuuid"),
        *("model", "mountpoint"),
    )
    return {
        "name": path.rsplit("/", 1)[-1],
        "path": path,
        "type": kind,
        "size": size,
        **{column: fields.get(column) for column in columns},
        **({"children": list(children)} if children else {}),
    }


def luks(path: str, uuid: str, *inside: object, **fields: str) -> dict[str, Any]:
    """Return an encrypted partition, with what is open in it."""
    return device(
        path,
        "part",
        *inside,
        size=None,
        fstype="crypto_LUKS",
        uuid=uuid,
        **fields,
    )


DRIVES = (
    device(
        "/dev/sda",
        "disk",
        luks("/dev/sda1", LOCKED, label="crypt-a", partlabel="my drive"),
    ),
    device(
        "/dev/sdb",
        "disk",
        luks(
            "/dev/sdb1",
            UNLOCKED,
            device("/dev/mapper/b", "crypt", fstype="btrfs", uuid=OTHER, label="b"),
        ),
    ),
    device(
        "/dev/sdc",
        "disk",
        luks(
            "/dev/sdc1",
            LVM,
            device(
                "/dev/mapper/c",
                "crypt",
                device("/dev/mapper/vg-one", "lvm", fstype="ext4", label="lv one"),
                fstype="LVM2_member",
            ),
        ),
    ),
    device("/dev/sdd", "disk", fstype="ext4", uuid=PLAIN, label="plain"),
    device("/dev/sde", "disk"),
    device("/dev/sdf", "disk", device("/dev/sdf1", "part", partuuid=VERACRYPT)),
)
DISKS = {"usb-A": "/dev/sda", "usb-B": "/dev/sdb", "usb-E": "/dev/sde"}


def host(*devices: object) -> FakeCommandRunner:
    """Return a host with *devices*, or the drives of DRIVES."""
    fake = FakeCommandRunner().on(
        "lsblk",
        returns=completed(stdout=json.dumps({"blockdevices": devices or DRIVES})),
    )
    for name, path in DISKS.items():
        link = f"/dev/disk/by-id/{name}"
        fake.on("readlink", "-m", link, returns=completed(stdout=f"{path}\n"))
    fake.on("readlink", returns=completed(stdout="/dev/disk/by-id/usb-Z\n"))
    return fake.on(
        "udevadm",
        "info",
        returns=completed(stdout="disk/by-uuid/x disk/by-id/usb-B disk/by-id/ata-B\n"),
    )
