"""Tests for the engine that opens VeraCrypt volumes on macOS."""

import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from nbkp.config import LocalVolume, VeraCryptMountConfig
from nbkp.mountengine.results import MountFailureKind, UmountFailureKind
from nbkp.mountengine.veracrypt.checks import VERACRYPT
from tests.fakes import completed
from tests.mountengine._macos import (
    FakeMac,
    engine_for,
    holding,
    macos_volume,
    mount,
    plist,
    umount,
)

_IMAGE = "/Users/me/my photos.hc"
_TEXT = [VERACRYPT, "--text", "--non-interactive"]
_CLOSE = [*_TEXT, "--dismount", _IMAGE]

# What VeraCrypt 1.26.31 and macOS 27.3 print, less the start of the path.
_AUX = "/private/var/folders/x/T/.veracrypt_aux_501-a/.veracrypt_aux_mnt-b/volume.dmg"
_NONE_LISTED = completed(1, stderr="Error: No volumes mounted.\n")
_NOT_ATTACHED = plist({"images": []})


def _listed(device: str = "/dev/disk9") -> subprocess.CompletedProcess[str]:
    return completed(0, f"1: /Users/me/a.hc /dev/disk7 -\n2: '{_IMAGE}' {device} - \n")


def _attached(
    *entities: dict[str, str],
    path: str = _AUX,
) -> subprocess.CompletedProcess[str]:
    return plist({"images": [{"image-path": path, "system-entities": entities}]})


# HFS+ is on the disk itself, and APFS on a disk of its own.
_HFS = {"dev-entry": "/dev/disk9"}
_APFS = [_HFS, {"dev-entry": "/dev/disk10"}, {"dev-entry": "/dev/disk10s1"}]


_HOLDS_HFS = {"/dev/disk9": {"VolumeUUID": "A"}}
_HOLDS_APFS = {"/dev/disk10s1": {"VolumeUUID": "B"}}


def _volume(pim: int | None = None) -> LocalVolume:
    return macos_volume(
        VeraCryptMountConfig(image=_IMAGE, passphrase_id="photos", pim=pim),
    )


def _mac(
    *states: tuple[
        subprocess.CompletedProcess[str],
        subprocess.CompletedProcess[str],
    ],
    volumes: dict[str, dict[str, str]] = _HOLDS_HFS,
) -> FakeMac:
    """Build a Mac in *states*, one read after the other: listed, then attached."""
    return FakeMac(
        holding(volumes)
        .on(*_TEXT, "--list", returns=[listed for listed, _ in states])
        .on("hdiutil", returns=[attached for _, attached in states]),
    )


_CLOSED = (_NONE_LISTED, _NOT_ATTACHED)
_OPEN = (_listed(), _attached(_HFS))
_MOUNTED = (_listed(), _attached({**_HFS, "mount-point": "/Volumes/photos"}))


def test_what_a_drive_that_was_pulled_out_left_open_is_closed() -> None:
    mac = _mac(_MOUNTED, _OPEN, _CLOSED)
    mac.commands.on("test", returns=completed(1))

    assert umount(_volume(), mac).success
    assert mac.changes() == [["diskutil", "unmount", "/dev/disk9"], _CLOSE]


def test_what_is_still_open_once_the_drive_is_back_is_not_used() -> None:
    mac = replace(_mac(_MOUNTED), registered=("disk9", "disk2s1"))

    result, _ = mount(_volume(), mac)

    assert result.failure_reason is MountFailureKind.IMAGE_LEFT_OPEN
    assert result.failure is not None
    assert result.failure.left_over == "/dev/disk9"
    assert mac.changes() == []


class TestMount:
    @pytest.mark.parametrize(("pim", "option"), [(None, "--pim=0"), (600, "--pim=600")])
    def test_opens_then_mounts(self, pim: int | None, option: str) -> None:
        mac = _mac(_CLOSED, _OPEN, _MOUNTED)

        result, found = mount(_volume(pim), mac)

        assert result.success, result
        assert result.effective_path == "/Volumes/photos"
        assert [(f.unlocked, f.mounted) for f in found] == [(False, False)]
        opened, mounted = mac.changes()
        assert option in opened
        assert opened[-2:] == ["--mount", _IMAGE]
        assert mounted == ["diskutil", "mount", "/dev/disk9"]

    @pytest.mark.parametrize("stale", [_CLOSED, (_listed(), _NOT_ATTACHED)])
    def test_waits_for_macos_to_list_the_open_volume(
        self,
        stale: tuple[
            subprocess.CompletedProcess[str],
            subprocess.CompletedProcess[str],
        ],
    ) -> None:
        mac = _mac(_CLOSED, stale, _OPEN, _MOUNTED)

        result, _ = mount(_volume(), mac)

        assert result.success, result
        assert [c[-2:] for c in mac.changes()] == [
            ["--mount", _IMAGE],
            ["mount", "/dev/disk9"],
        ]

    def test_is_asked_nothing_and_shows_the_password_to_nobody(self) -> None:
        mac = _mac(_CLOSED, _OPEN, _MOUNTED)

        mount(_volume(), mac)

        [opened] = [c for c in mac.commands.calls if "--mount" in c.cmd]
        assert opened.stdin == "secret"
        # Each of these answers a question.
        assert {"--stdin", "--keyfiles=", "--protect-hidden=no"} <= set(opened.cmd)
        assert not any("secret" in arg for c in mac.commands.calls for arg in c.cmd)

    def test_mounts_the_apfs_volume_and_not_its_disk(self) -> None:
        mounted = {**_APFS[2], "mount-point": "/Volumes/photos"}
        # VeraCrypt lists the device of what is mounted, and else the disk.
        mac = _mac(
            _CLOSED,
            (_listed(), _attached(*_APFS)),
            (_listed("/dev/disk10s1"), _attached(*_APFS[:2], mounted)),
            volumes=_HOLDS_APFS,
        )

        result, _ = mount(_volume(), mac)

        assert result.success, result
        assert mac.changes()[-1] == ["diskutil", "mount", "/dev/disk10s1"]

    def test_leaves_a_mounted_one_alone(self) -> None:
        mac = _mac(_MOUNTED)

        result, found = mount(_volume(), mac)

        assert result.success
        assert mac.changes() == []
        assert [(f.unlocked, f.mounted) for f in found] == [(True, True)]

    def test_another_open_volume_is_not_this_one(self) -> None:
        listed = completed(0, "1: /Users/me/a.hc /dev/disk7 -\n")
        mac = _mac((listed, _attached({"dev-entry": "/dev/disk7"})), _OPEN, _MOUNTED)

        result, found = mount(_volume(), mac)

        assert result.success
        assert [(f.unlocked, f.mounted) for f in found] == [(False, False)]

    def test_a_file_that_does_not_exist(self) -> None:
        mac = _mac(_CLOSED)
        mac.commands.on("test", returns=completed(1))

        result, _ = mount(_volume(), mac)

        assert result.failure_reason == MountFailureKind.DEVICE_NOT_PRESENT
        assert result.failure is not None
        assert result.failure.image == _IMAGE

    def test_a_wrong_password_is_tried_once(self) -> None:
        mac = _mac(_CLOSED)
        mac.commands.on(
            *(*_TEXT, "--stdin"),
            returns=completed(1, stderr="Error: Operation failed\n"),
        )

        result, _ = mount(_volume(), mac)

        assert result.failure_reason == MountFailureKind.UNLOCK_FAILED
        assert len(mac.changes()) == 1

    def test_a_mac_without_veracrypt(self) -> None:
        mac = _mac((completed(127, stderr="not found"), _NOT_ATTACHED))

        result, _ = mount(_volume(), mac)

        assert result.failure_reason == MountFailureKind.TOOL_NOT_AVAILABLE
        assert result.failure is not None
        assert result.failure.tool == "VeraCrypt"


class TestRead:
    def _open(self, mac: FakeMac) -> bool | None:
        capabilities = engine_for(_volume()).check(
            _volume(),
            {},
            tools=None,
            observation=None,
            run=mac,
        )
        return capabilities.unlocked

    def test_no_open_volume_is_told_in_any_language(self) -> None:
        listed = completed(1, stderr="Fehler: Es sind keine Volumes eingehängt.")
        assert self._open(_mac((listed, _NOT_ATTACHED))) is False

    def test_a_list_that_fails_while_a_volume_is_open_is_not_believed(self) -> None:
        failed = completed(1, stderr="Error: cannot connect")
        assert self._open(_mac((failed, _attached(_HFS)))) is None

    def test_finds_it_through_a_link(self, tmp_path: Path) -> None:
        image = tmp_path / "photos.hc"
        image.touch()
        link = tmp_path / "link.hc"
        link.symlink_to(image)
        volume = macos_volume(
            VeraCryptMountConfig(image=str(link), passphrase_id="photos"),
        )
        listed = completed(0, f"1: {image} /dev/disk9 -\n")

        result, found = mount(volume, _mac((listed, _attached(_HFS)), _MOUNTED))

        assert [(f.unlocked, f.mounted) for f in found] == [(True, False)]
        assert result.unlocked is True


class TestUmount:
    def test_unmounts_then_closes(self) -> None:
        mac = _mac(_MOUNTED, _CLOSED)

        assert umount(_volume(), mac).success
        assert mac.changes() == [["diskutil", "unmount", "/dev/disk9"], _CLOSE]

    def test_a_volume_in_use_is_tried_again_then_reported(self) -> None:
        mac = _mac(_MOUNTED)
        in_use = "Error: The volume is in use. Close files and applications using it"
        mac.commands.on(*_CLOSE, returns=completed(1, stderr=in_use))

        result = umount(_volume(), mac)

        assert result.failure_reason == UmountFailureKind.LOCK_FAILED
        assert result.failure is not None
        assert result.failure.message == in_use
        assert mac.changes().count(_CLOSE) > 1
