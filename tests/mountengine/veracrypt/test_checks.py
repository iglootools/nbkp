"""Tests for what preflight reads of VeraCrypt on a Mac."""

import pytest

from nbkp.config import LocalVolume
from nbkp.mountengine.capabilities import MountToolCapabilities
from nbkp.mountengine.engines import probe_mount_tools
from nbkp.mountengine.veracrypt.checks import VERACRYPT
from tests.fakes import FakeCommandRunner, completed
from tests.mountengine._macos import FakeMac


def _probe(mac: FakeMac, *, which: str | None = "/usr/sbin") -> MountToolCapabilities:
    return probe_mount_tools(
        {"veracrypt"},
        LocalVolume(slug="photos", path="/Volumes/photos"),
        {},
        run=mac,
        which=lambda _: which,
    )


def _mac(
    version: str = "1.26.31\n",
    *failing: tuple[str, ...],
) -> FakeMac:
    commands = (
        FakeCommandRunner()
        .on("sw_vers", returns=completed(0, "27.3\n"))
        .on("plutil", returns=completed(0, version))
    )
    for command in failing:
        commands.on(*command, returns=completed(1))
    return FakeMac(commands)


def _state(tools: MountToolCapabilities) -> tuple[bool | None, bool | None]:
    return tools.has_veracrypt, tools.veracrypt_uses_fuse_t


@pytest.mark.parametrize(
    ("version", "supported"),
    [
        ("1.26.31\n", True),
        ("1.27\n", True),
        ("1.26.7\n", False),
        ("", None),
    ],
)
def test_compares_the_version(version: str, *, supported: bool | None) -> None:
    tools = _probe(_mac(version))

    assert _state(tools) == (True, True)
    assert tools.veracrypt_supported is supported
    assert tools.macos_supported is True


@pytest.mark.parametrize(
    "failing",
    [("grep",), ("test", "-e")],
    ids=["other build", "no FUSE-T"],
)
def test_both_the_build_and_the_library_are_needed(failing: tuple[str, ...]) -> None:
    assert _state(_probe(_mac("1.26.31", failing))) == (True, False)


def test_a_mac_without_veracrypt() -> None:
    assert _state(_probe(_mac("", ("test", "-x")))) == (False, None)


def test_veracrypt_is_never_started() -> None:
    # Without its library it is aborted, and macOS may report that in a window.
    mac = _mac()

    _probe(mac)

    assert not [cmd for cmd in mac.commands.commands if cmd[0] == VERACRYPT]


def test_a_host_that_is_no_mac_is_asked_nothing_more() -> None:
    mac = _mac()

    assert _probe(mac, which=None) == MountToolCapabilities(has_diskutil=False)
    assert mac.commands.commands == []
