"""Tests for the APFS engine: how it finds, unlocks and locks a volume."""

import subprocess

from nbkp.config import ApfsMountConfig, LocalVolume
from nbkp.mountengine.restore import FoundState
from nbkp.mountengine.results import MountFailureKind, UmountFailureKind
from tests.fakes import FakeCommandRunner, completed
from tests.mountengine._macos import (
    FakeMac,
    engine_for,
    macos_volume,
    mount,
    plist,
    umount,
)

_UUID = "382A284C-D39A-4DB0-A9F8-AEE8A85F0594"
_UNLOCK = [
    *("diskutil", "apfs", "unlockVolume", _UUID),
    *("-stdinpassphrase", "-nomount"),
]


def _info(*, locked: bool, mountpoint: str = "") -> subprocess.CompletedProcess[str]:
    return plist(
        {"DeviceIdentifier": "disk6s1", "Locked": locked, "MountPoint": mountpoint},
    )


_LOCKED = _info(locked=True)
_UNLOCKED = _info(locked=False)
_MOUNTED = _info(locked=False, mountpoint="/Volumes/nano")


def _volume() -> LocalVolume:
    return macos_volume(ApfsMountConfig(volume_uuid=_UUID, passphrase_id="nano"))


def _mac(*states: subprocess.CompletedProcess[str]) -> FakeMac:
    return FakeMac(FakeCommandRunner().on("diskutil", "info", returns=list(states)))


def test_unlocks_then_mounts() -> None:
    mac = _mac(_LOCKED, _UNLOCKED, _MOUNTED)

    result, found = mount(_volume(), mac)

    assert result.success, result
    assert result.effective_path == "/Volumes/nano"
    assert mac.changes() == [_UNLOCK, ["diskutil", "mount", "disk6s1"]]
    assert [(f.unlocked, f.mounted) for f in found] == [(False, False)]
    assert [c.stdin for c in mac.commands.calls if c.cmd == _UNLOCK] == ["secret"]


def test_waits_for_macos_to_show_it_unlocked() -> None:
    mac = _mac(_LOCKED, _LOCKED, _UNLOCKED, _MOUNTED)

    result, _ = mount(_volume(), mac)

    assert result.success, result
    assert mac.changes() == [_UNLOCK, ["diskutil", "mount", "disk6s1"]]


def test_unmounts_then_locks() -> None:
    mac = _mac(_MOUNTED, _LOCKED)

    assert umount(_volume(), mac).success
    assert mac.changes() == [
        ["diskutil", "unmount", "disk6s1"],
        ["diskutil", "apfs", "lockVolume", "disk6s1"],
    ]


def test_a_volume_that_macos_locked_first_is_no_failure() -> None:
    mac = _mac(_MOUNTED, _LOCKED)
    mac.commands.on("diskutil", "apfs", returns=completed(1, "is already locked"))

    assert umount(_volume(), mac).success


def test_a_volume_left_unlocked_is_a_failure() -> None:
    mac = _mac(_MOUNTED, _UNLOCKED)
    mac.commands.on("diskutil", "apfs", returns=completed(1, "Error locking"))

    result = umount(_volume(), mac)

    assert result.failure_reason == UmountFailureKind.LOCK_FAILED


def test_does_nothing_to_a_locked_one() -> None:
    mac = _mac(_LOCKED)

    assert umount(_volume(), mac).success
    assert mac.changes() == []


class TestUnencrypted:
    """A volume whose config names no passphrase."""

    _PLAIN = macos_volume(ApfsMountConfig(volume_uuid=_UUID))

    def test_is_only_mounted(self) -> None:
        mac = _mac(_UNLOCKED, _MOUNTED)

        result, found = mount(self._PLAIN, mac)

        assert result.success, result
        assert (result.unlocked, result.mounted) == (None, True)
        assert mac.changes() == [["diskutil", "mount", "disk6s1"]]
        assert found == [FoundState(unlocked=None, mounted=False)]

    def test_is_only_unmounted(self) -> None:
        mac = _mac(_MOUNTED, _UNLOCKED)

        assert umount(self._PLAIN, mac).success
        assert mac.changes() == [["diskutil", "unmount", "disk6s1"]]

    def test_one_that_is_locked_after_all_is_not_touched(self) -> None:
        mac = _mac(_LOCKED)

        result, _ = mount(self._PLAIN, mac)

        assert result.failure_reason == MountFailureKind.PASSPHRASE_ID_MISSING
        assert mac.changes() == []

    def test_a_check_says_that_the_passphrase_id_is_missing(self) -> None:
        caps = engine_for(self._PLAIN).check(
            self._PLAIN,
            {},
            tools=None,
            observation=None,
            run=_mac(_LOCKED),
        )

        assert caps.unlocked is False
        assert caps.mount_failure_reason == MountFailureKind.PASSPHRASE_ID_MISSING


def test_a_drive_that_is_not_plugged_in() -> None:
    absent = plist({"Error": True, "ErrorMessage": f"Could not find disk: {_UUID}"})

    result, _ = mount(_volume(), _mac(absent))

    assert result.failure_reason == MountFailureKind.DEVICE_NOT_PRESENT
    assert result.failure is not None
    assert result.failure.device_uuid == _UUID


def test_another_error_is_not_an_absent_drive() -> None:
    broken = plist({"Error": True, "ErrorMessage": "Unable to run"})

    result, _ = mount(_volume(), _mac(broken))

    assert result.failure_reason == MountFailureKind.PROBE_FAILED
    assert result.failure is not None
    assert result.failure.message == "Unable to run"
