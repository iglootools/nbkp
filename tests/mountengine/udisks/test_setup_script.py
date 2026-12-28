"""Tests for the script that sets up a host."""

import re

import pytest

from nbkp.config import UdisksMountConfig
from nbkp.mountengine.udisks.host_setup import (
    BackupTools,
    Distro,
    SetupPart,
    generate_setup_script,
    setup_steps,
)
from tests.fixtures.udisks_hosts import VOLUME, udisks_host

_DRIVE = UdisksMountConfig(device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6")


def test_main_shows_the_steps_in_order() -> None:
    host = udisks_host(_DRIVE, btrfs=True)
    script = generate_setup_script(host)
    main = script.partition("main() {")[2].partition("    fi\n")[2]
    called = re.findall(r"^    (\w+)$", main, re.MULTILINE)
    assert called == [step.function for step in setup_steps(host)]
    assert "allow_snapshot_deletion" in called


@pytest.mark.parametrize(
    ("part", "steps"),
    [
        (SetupPart.APPS, ["install_packages"]),
        (SetupPart.CONF, ["install_polkit_rule", "restart_udisks"]),
    ],
)
def test_a_part_can_be_done_alone(part: SetupPart, steps: list[str]) -> None:
    host = udisks_host(_DRIVE)
    assert [step.function for step in setup_steps(host, parts={part})] == steps
    # Not ready, as far as the script knows.
    assert "ready for nbkp" not in generate_setup_script(host, parts={part})
    assert "ready for nbkp" in generate_setup_script(host)


def test_the_tools_of_the_syncs_are_installed_too() -> None:
    tools = BackupTools(apt=("sqlite3",), dnf=("sqlite",), unpackaged=("my-tool",))
    script = generate_setup_script(udisks_host(_DRIVE), tools=tools)
    assert "Timeout=300 udisks2 polkitd sqlite3\n" in script
    assert "dnf install -y udisks2 polkit sqlite\n" in script
    # It can be the user's own, and the script can be uploaded.
    assert "my-tool" not in script


def test_a_script_cut_short_does_nothing() -> None:
    script = generate_setup_script(udisks_host(_DRIVE))
    assert script.endswith("\n}\n\nmain\n")


def test_the_script_names_neither_the_host_nor_its_volumes() -> None:
    """It can be uploaded."""
    script = generate_setup_script(udisks_host(_DRIVE))
    assert VOLUME not in script
    assert "localhost" not in script


def test_a_user_name_cannot_end_the_file_in_the_script() -> None:
    script = generate_setup_script(
        udisks_host(_DRIVE, user="x\nEND_OF_NBKP_FILE\nreboot"),
    )
    assert script.count("\nEND_OF_NBKP_FILE\n") == 1
    assert "\nreboot" not in script


@pytest.mark.parametrize(
    ("distro", "used", "left_out"),
    [
        (
            Distro.DEBIAN,
            "Timeout=300 udisks2 polkitd\n",
            "dnf",
        ),
        (
            Distro.UBUNTU,
            "Timeout=300 udisks2 polkitd\n",
            "dnf",
        ),
        (Distro.FEDORA, "dnf install -y udisks2 polkit\n", "apt"),
    ],
)
def test_a_chosen_distribution_is_not_looked_for(
    distro: Distro,
    used: str,
    left_out: str,
) -> None:
    script = generate_setup_script(udisks_host(_DRIVE), distro)
    assert used in script
    assert left_out not in script
    assert "command -v" not in script
