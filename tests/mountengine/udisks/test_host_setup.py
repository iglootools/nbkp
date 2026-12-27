"""Tests for the steps that set up a host."""

import pytest

from nbkp.config import (
    LuksEncryptionConfig,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
)
from nbkp.mountengine.udisks.host_setup import Distro, setup_steps
from nbkp.mountengine.udisks.hosts import UdisksHost
from tests.fixtures.udisks_hosts import udisks_host

_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_DRIVE = UdisksMountConfig(device_uuid=_UUID)
_VERACRYPT = UdisksMountConfig(
    image="/srv/a.hc",
    encryption=VeraCryptEncryptionConfig(passphrase_id="vc"),
)
_LVM = UdisksMountConfig(
    device_uuid=_UUID,
    encryption=LuksEncryptionConfig(passphrase_id="lvm"),
    logical_volume="vg/lv",
)
_INNER = UdisksMountConfig(
    device_uuid=_UUID,
    encryption=LuksEncryptionConfig(passphrase_id="p"),
    volume_uuid=_UUID,
)


@pytest.mark.parametrize(
    ("host", "packages", "files"),
    [
        (udisks_host(_DRIVE), "udisks2 polkitd", []),
        (udisks_host(_VERACRYPT), "udisks2 polkitd", ["tcrypt.conf"]),
        (udisks_host(_LVM), "udisks2 polkitd udisks2-lvm2", []),
        (udisks_host(_INNER), "udisks2 polkitd python3", []),
        (
            udisks_host(_DRIVE, btrfs=True),
            "udisks2 polkitd udisks2-btrfs",
            ["mount_options.conf"],
        ),
        # Its fstab entry has the mount option.
        (
            udisks_host(_DRIVE, btrfs=True, path="/mnt/x"),
            "udisks2 polkitd udisks2-btrfs",
            [],
        ),
    ],
)
def test_a_host_gets_only_what_its_volumes_need(
    host: UdisksHost,
    packages: str,
    files: list[str],
) -> None:
    install, rule, *others, restart = [
        "\n".join(f"{snippet.path} {snippet.code}" for snippet in step.snippets)
        for step in setup_steps(host)
    ]
    assert f"sudo apt install {packages}\n" in install
    assert "50-nbkp.rules" in rule
    assert len(others) == len(files)
    assert all(file in other for file, other in zip(files, others, strict=True))
    assert "restart udisks2" in restart


@pytest.mark.parametrize(
    ("distro", "command"),
    [
        (Distro.DEBIAN, "sudo apt install udisks2 polkitd"),
        (Distro.UBUNTU, "sudo apt install udisks2 polkitd"),
        (Distro.FEDORA, "sudo dnf install udisks2 polkit"),
    ],
)
def test_only_the_commands_of_a_chosen_distribution_are_shown(
    distro: Distro,
    command: str,
) -> None:
    [snippet] = setup_steps(udisks_host(_DRIVE), distro)[0].snippets
    assert snippet.code == command
