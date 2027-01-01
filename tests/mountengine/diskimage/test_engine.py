"""Tests for the disk image engine, and for what it shares with the APFS engine."""

import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import CredentialId, DiskImageMountConfig, LocalVolume, UmountPolicy
from nbkp.credentials import CredentialError, CredentialErrorKind
from nbkp.mountengine.capabilities import MountToolCapabilities
from nbkp.mountengine.observation import MountObservation
from nbkp.mountengine.restore import (
    FoundState,
    KeepReason,
    UmountGoal,
    plan_umount,
)
from nbkp.mountengine.results import (
    ImageVolume,
    LifecycleStep,
    MountFailureKind,
    UmountFailureKind,
)
from tests.fakes import FakeCommandRunner, completed
from tests.mountengine._macos import (
    FakeMac,
    engine_for,
    holding,
    macos_volume,
    mount,
    plist,
    readings,
    umount,
)

_IMAGE = "/Users/me/docs.dmg"
_UUID = "c3f98cb0-5cf6-3c41-9c80-71dfc5296fad"
_PHOTOS_UUID = "1653E897-6197-4423-BF49-60F2D8C94A77"
_OTHER = {
    "image-path": "/Users/me/other.dmg",
    "system-entities": [{"dev-entry": "/dev/disk3", "mount-point": "/Volumes/other"}],
}
# What `hdiutil info -plist` lists for an attached image, on macOS 27.3: the disk, its
# EFI partition and its HFS+ volume.
_DISK = {"dev-entry": "/dev/disk4", "content-hint": "GUID_partition_scheme"}
_EFI = {"dev-entry": "/dev/disk4s1", "content-hint": "EFI"}
_VOLUME = {"dev-entry": "/dev/disk4s2", "content-hint": "48465300-0000-11AA"}

_ATTACH = [
    *("diskutil", "image", "attach", "--stdinpassphrase", "--noMount"),
    _IMAGE,
]
_MOUNT = ["diskutil", "mount", "/dev/disk4s2"]
_UNMOUNT = ["diskutil", "unmount", "/dev/disk4s2"]
_FORCED_UNMOUNT = ["diskutil", "unmount", "force", "/dev/disk4s2"]
_EJECT = ["diskutil", "eject", "/dev/disk4"]

_DETACHED = plist({"images": [_OTHER]})
_ATTACHED = plist(
    {
        "images": [
            _OTHER,
            {"image-path": _IMAGE, "system-entities": [_DISK, _EFI, _VOLUME]},
        ],
    },
)


def _mounted_at(mountpoint: str) -> subprocess.CompletedProcess[str]:
    volume = {**_VOLUME, "mount-point": mountpoint}
    return plist(
        {"images": [{"image-path": _IMAGE, "system-entities": [_DISK, _EFI, volume]}]},
    )


_MOUNTED = _mounted_at("/Volumes/docs")


def _volume(path: str | None = "/Volumes/docs") -> LocalVolume:
    return macos_volume(
        DiskImageMountConfig(image=_IMAGE, passphrase_id="docs"),
        path=path,
    )


def _mac(*states: subprocess.CompletedProcess[str]) -> FakeMac:
    """Build a Mac whose attached images are *states*, one read after the other."""
    commands = holding({"/dev/disk4s2": {"VolumeUUID": _UUID, "VolumeName": "docs"}})
    return FakeMac(commands.on("hdiutil", returns=readings(_IMAGE, *states)))


def _without_image(*states: subprocess.CompletedProcess[str]) -> FakeMac:
    """Build the same Mac, once the drive with the image on it is gone."""
    mac = _mac(*states)
    mac.commands.on("test", returns=completed(1))
    return mac


class TestADriveThatWasPulledOut:
    def test_what_it_left_open_is_not_mounted(self) -> None:
        mac = _without_image(_MOUNTED)

        result, found = mount(_volume(), mac)

        assert result.failure_reason is MountFailureKind.DEVICE_NOT_PRESENT
        assert found == []
        assert mac.changes() == []

    def test_what_it_left_open_is_closed(self) -> None:
        mac = _without_image(_MOUNTED, _ATTACHED, _DETACHED)

        assert umount(_volume(), mac).success
        assert mac.changes() == [_UNMOUNT, _EJECT]

    def test_macos_may_close_it_first(self) -> None:
        mac = _without_image(_MOUNTED, _DETACHED)
        mac.commands.on("diskutil", "unmount", returns=completed(1, stderr="gone"))
        mac.commands.on("diskutil", "eject", returns=completed(1, stderr="gone"))

        assert umount(_volume(), mac).success

    def test_one_that_stays_mounted_is_a_failure(self) -> None:
        mac = _without_image(_MOUNTED)
        mac.commands.on("diskutil", "unmount", returns=completed(1, stderr="no"))

        result = umount(_volume(), mac)

        assert result.failure_reason is UmountFailureKind.UNMOUNT_FAILED

    def test_it_is_read_as_absent(self) -> None:
        volume = _volume("/elsewhere")
        caps = engine_for(volume).check(
            volume,
            {},
            tools=None,
            observation=None,
            run=_without_image(_MOUNTED),
        )
        assert (caps.device_present, caps.mounted) == (False, True)
        assert caps.mount_failure_reason is None


_CUT_OFF = completed(1, stderr="dd: /dev/rdisk4: Input/output error")


def _with_drive_back(*states: subprocess.CompletedProcess[str]) -> FakeMac:
    """Build a Mac whose image was attached before its drive was plugged in."""
    return replace(_mac(*states), registered=("disk4", "disk2s1"))


class TestADriveThatIsBack:
    """The image is there again, but what was open before cannot be used."""

    def test_what_is_still_open_is_not_used(self) -> None:
        mac = _with_drive_back(_MOUNTED)

        result, _ = mount(_volume(), mac)

        assert result.failure_reason is MountFailureKind.IMAGE_LEFT_OPEN
        assert result.failure is not None
        assert result.failure.left_over == "/dev/disk4"
        assert result.failure.image == _IMAGE
        assert mac.changes() == []

    @pytest.mark.parametrize("error", ["Input/output error", "Device not configured"])
    def test_nor_is_one_whose_disk_cannot_be_read(self, error: str) -> None:
        mac = _mac(_MOUNTED)
        failed = completed(1, stderr=f"dd: /dev/rdisk4: {error}")
        mac.commands.on("/bin/dd", returns=failed)

        result, _ = mount(_volume(), mac)

        assert result.failure_reason is MountFailureKind.IMAGE_LEFT_OPEN

    def test_it_is_read_as_left_open(self) -> None:
        volume = _volume("/elsewhere")

        caps = engine_for(volume).check(
            volume,
            {},
            tools=None,
            observation=None,
            run=_with_drive_back(_MOUNTED),
        )

        assert (caps.device_present, caps.mounted) == (True, True)
        assert caps.mount_failure_reason is MountFailureKind.IMAGE_LEFT_OPEN

    def test_it_is_closed(self) -> None:
        mac = _with_drive_back(_MOUNTED, _ATTACHED, _DETACHED)

        assert umount(_volume(), mac).success
        assert mac.changes() == [_UNMOUNT, _EJECT]

    def test_it_is_unmounted_by_force_when_macos_refuses(self) -> None:
        mac = _with_drive_back(_MOUNTED, _ATTACHED, _DETACHED)
        mac.commands.on(*_UNMOUNT, returns=completed(1, stdout="failed to unmount"))

        assert umount(_volume(), mac).success
        assert mac.changes() == [_UNMOUNT, _FORCED_UNMOUNT, _EJECT]

    def test_never_by_force_while_a_program_uses_it(self) -> None:
        mac = _with_drive_back(_MOUNTED)
        in_use = completed(1, stdout="failed to unmount: dissented by PID 7")
        mac.commands.on(*_UNMOUNT, returns=in_use)

        assert not umount(_volume(), mac).success
        assert _FORCED_UNMOUNT not in mac.changes()

    def test_an_image_that_works_is_never_unmounted_by_force(self) -> None:
        mac = _mac(_MOUNTED)
        mac.commands.on(*_UNMOUNT, returns=completed(1, stdout="failed to unmount"))

        assert not umount(_volume(), mac).success
        assert _FORCED_UNMOUNT not in mac.changes()

    def test_an_image_attached_after_its_drive_is_used(self) -> None:
        mac = replace(_mac(_MOUNTED), registered=("disk2s1", "disk4"))

        assert mount(_volume(), mac)[0].success

    def test_one_that_macos_is_closing_is_attached_anew(self) -> None:
        mac = _mac(_MOUNTED, _DETACHED, _ATTACHED, _MOUNTED)

        result, _ = mount(_volume(), replace(mac, registered=("disk2s1",)))

        assert result.success, result
        assert mac.changes() == [_ATTACH, _MOUNT]

    def test_one_whose_disk_is_another_image_by_now_is_attached_anew(self) -> None:
        """Else the volume would be taken for mounted, where nothing is anymore."""
        mac = replace(
            _mac(_MOUNTED, _DETACHED, _ATTACHED, _MOUNTED),
            registered_before=iter([("disk4", "disk2s1"), ("disk2s1", "disk4")]),
        )

        result, _ = mount(_volume(), mac)

        assert result.success, result
        assert mac.changes() == [_ATTACH, _MOUNT]

    def test_a_disk_that_only_another_user_can_read_is_used(self) -> None:
        mac = _mac(_MOUNTED)
        mac.commands.on("/bin/dd", returns=completed(1, stderr="dd: Permission denied"))

        assert mount(_volume(), mac)[0].success

    def test_an_image_just_attached_is_not_read_too_early(self) -> None:
        mac = _mac(_DETACHED, _ATTACHED, _MOUNTED)
        mac.commands.on("/bin/dd", returns=_CUT_OFF)

        assert mount(_volume(), mac)[0].success


class TestMount:
    def test_attaches_then_mounts(self) -> None:
        mac = _mac(_DETACHED, _ATTACHED, _MOUNTED)

        result, found = mount(_volume(), mac)

        assert result.success, result
        assert result.effective_path == "/Volumes/docs"
        assert mac.changes() == [_ATTACH, _MOUNT]
        assert [(f.unlocked, f.mounted) for f in found] == [(False, False)]

    def test_gives_the_passphrase_on_stdin_only(self) -> None:
        # Without --stdinpassphrase, macOS asks for it in a dialog and waits.
        mac = _mac(_DETACHED, _ATTACHED, _MOUNTED)

        mount(_volume(), mac)

        [attach] = [c for c in mac.commands.calls if c.cmd == _ATTACH]
        assert attach.stdin == "secret"
        assert not any("secret" in arg for c in mac.commands.calls for arg in c.cmd)

    def test_only_attaching_opens_the_image(self) -> None:
        mac = _mac(_DETACHED, _ATTACHED, _MOUNTED)

        mount(_volume(), mac)

        opened = mac.commands.commands_starting_with("diskutil", "image")
        assert opened == [_ATTACH]

    def test_waits_for_macos_to_list_the_attached_image(self) -> None:
        mac = _mac(_DETACHED, _DETACHED, _ATTACHED, _MOUNTED)

        result, _ = mount(_volume(), mac)

        assert result.success, result
        assert mac.changes() == [_ATTACH, _MOUNT]

    def test_an_image_that_macos_never_lists_is_attached_once(self) -> None:
        mac = _mac(_DETACHED)

        result, _ = mount(_volume(), mac)

        assert result.failure_reason == MountFailureKind.UNLOCK_FAILED
        assert mac.changes() == [_ATTACH]

    def test_waits_for_macos_to_say_where_it_is_mounted(self) -> None:
        mac = _mac(_DETACHED, _ATTACHED, _ATTACHED, _ATTACHED, _MOUNTED)

        result, _ = mount(_volume(), mac)

        assert result.success, result
        assert mac.changes() == [_ATTACH, _MOUNT]

    def test_a_volume_that_never_shows_as_mounted_fails(self) -> None:
        result, _ = mount(_volume(), _mac(_DETACHED, _ATTACHED))

        assert result.failure_reason == MountFailureKind.MOUNT_FAILED

    def test_a_mounted_volume_that_diskutil_fails_to_describe(self) -> None:
        commands = holding({}).on("hdiutil", returns=_MOUNTED)

        result, _ = mount(_volume(), FakeMac(commands))

        assert result.success, result
        assert result.effective_path == "/Volumes/docs"

    def test_leaves_a_mounted_one_alone(self) -> None:
        mac = _mac(_MOUNTED)

        result, found = mount(_volume(), mac)

        assert result.success
        assert mac.changes() == []
        assert [(f.unlocked, f.mounted) for f in found] == [(True, True)]

    def test_one_that_macos_leaves_out_for_a_moment_is_found_open(self) -> None:
        """Regression: it was taken for closed, and closed after the run."""
        commands = holding({"/dev/disk4s2": {"VolumeUUID": _UUID}})
        mac = FakeMac(commands.on("hdiutil", returns=[_DETACHED, _MOUNTED]))

        result, found = mount(_volume(), mac)

        assert result.success
        assert mac.changes() == []
        assert [(f.unlocked, f.mounted) for f in found] == [(True, True)]

    def test_mounts_one_already_attached(self) -> None:
        mac = _mac(_ATTACHED, _MOUNTED)

        result, found = mount(_volume(), mac)

        assert result.success
        assert mac.changes() == [_MOUNT]
        assert [(f.unlocked, f.mounted) for f in found] == [(True, False)]

    def test_mounts_at_a_path_outside_volumes(self) -> None:
        mac = _mac(_ATTACHED, _mounted_at("/Users/me/mnt"))

        result, _ = mount(_volume("/Users/me/mnt"), mac)

        assert result.success
        assert mac.changes() == [
            ["diskutil", "mount", "-mountPoint", "/Users/me/mnt", "/dev/disk4s2"],
        ]

    def test_without_a_path_uses_the_one_macos_chose(self) -> None:
        result, _ = mount(_volume(None), _mac(_ATTACHED, _mounted_at("/Volumes/x 1")))

        assert result.success
        assert result.effective_path == "/Volumes/x 1"

    def test_a_volume_mounted_elsewhere_fails(self) -> None:
        result, _ = mount(_volume(), _mac(_mounted_at("/Volumes/docs 1")))

        assert result.failure_reason == MountFailureKind.MOUNTED_ELSEWHERE
        assert result.failure is not None
        assert result.failure.mounted_at == "/Volumes/docs 1"

    def test_an_image_that_does_not_exist(self) -> None:
        mac = _without_image(_DETACHED)

        result, found = mount(_volume(), mac)

        assert result.failure_reason == MountFailureKind.DEVICE_NOT_PRESENT
        assert result.failure is not None
        assert result.failure.image == _IMAGE
        assert found == []

    def test_an_image_that_cannot_be_looked_for_is_not_missing(self) -> None:
        mac = FakeMac(
            FakeCommandRunner()
            .on("test", returns=completed(1))
            .on("sh", returns=completed(3, stderr="/Users/me\n"))
            .on("hdiutil", returns=_DETACHED),
        )

        result, found = mount(_volume(), mac)

        assert result.failure_reason is MountFailureKind.IMAGE_UNREADABLE
        assert result.failure is not None
        assert result.failure.directory == "/Users/me"
        assert found == []

    def test_a_wrong_passphrase_is_tried_once(self) -> None:
        mac = _mac(_DETACHED)
        mac.commands.on(
            *("diskutil", "image"),
            returns=completed(1, stderr="Error: Incorrect passphrase\n"),
        )

        result, _ = mount(_volume(), mac)

        assert result.failure_reason == MountFailureKind.UNLOCK_FAILED
        assert result.failure is not None
        assert result.failure.message == "Error: Incorrect passphrase"
        assert mac.changes() == [_ATTACH]

    def test_a_passphrase_that_cannot_be_retrieved(self) -> None:
        def missing(passphrase_id: CredentialId) -> SecretStr:
            raise CredentialError(
                CredentialErrorKind.NOT_FOUND,
                credential_id=passphrase_id,
            )

        mac = _mac(_DETACHED)

        result, _ = mount(_volume(), mac, missing)

        assert result.failure_reason == MountFailureKind.PASSPHRASE_NOT_AVAILABLE
        assert mac.changes() == []

    @pytest.mark.parametrize("stopped", [143, 137])
    def test_a_command_that_took_too_long(self, stopped: int) -> None:
        mac = _mac(_DETACHED)
        mac.commands.on("diskutil", "image", returns=completed(stopped))

        result, _ = mount(_volume(), mac)

        assert result.failure_reason == MountFailureKind.UNLOCK_FAILED
        assert result.failure is not None
        assert result.failure.timed_out is True

    def test_a_state_that_cannot_be_read(self) -> None:
        mac = _mac(completed(1, stderr="hdiutil: info failed"))

        result, _ = mount(_volume(), mac)

        assert result.failure_reason == MountFailureKind.PROBE_FAILED
        assert result.failure is not None
        assert result.failure.command == "hdiutil info"

    def test_a_host_that_is_no_mac(self) -> None:
        result, _ = mount(_volume(), _mac(completed(127, stderr="hdiutil: not found")))

        assert result.failure_reason == MountFailureKind.TOOL_NOT_AVAILABLE


class TestUmount:
    def test_unmounts_then_detaches(self) -> None:
        mac = _mac(_MOUNTED, _DETACHED)

        assert umount(_volume(), mac).success
        assert mac.changes() == [_UNMOUNT, _EJECT]

    def test_leaves_what_was_found_attached(self) -> None:
        mac = _mac(_MOUNTED, _ATTACHED)
        goal = UmountGoal(
            unmount=True,
            lock=False,
            detach=False,
            kept=KeepReason.FOUND_UNLOCKED,
        )

        assert umount(_volume(), mac, goal).kept == KeepReason.FOUND_UNLOCKED
        assert mac.changes() == [_UNMOUNT]

    def test_a_goal_with_nothing_to_undo_runs_nothing(self) -> None:
        mac = _mac(_MOUNTED)
        goal = UmountGoal(
            unmount=False,
            lock=False,
            detach=False,
            kept=KeepReason.FOUND_MOUNTED,
        )

        assert umount(_volume(), mac, goal).success
        assert mac.commands.commands == []

    def test_does_not_eject_an_image_another_volume_uses(self) -> None:
        own = {**_VOLUME, "mount-point": "/Volumes/docs"}
        other = {"dev-entry": "/dev/disk4s3", "mount-point": "/Volumes/photos"}
        images = [
            plist({"images": [{"image-path": _IMAGE, "system-entities": entities}]})
            for entities in ([_DISK, own, other], [_DISK, _VOLUME, other])
        ]
        mac = _mac(*images)
        volume = macos_volume(
            DiskImageMountConfig(image=_IMAGE, passphrase_id="docs", volume_uuid=_UUID),
        )

        assert umount(volume, mac).kept == KeepReason.IMAGE_IN_USE
        assert mac.changes() == [_UNMOUNT]

    def test_does_nothing_to_a_detached_one(self) -> None:
        mac = _mac(_DETACHED)

        assert umount(_volume(), mac).success
        assert mac.changes() == []

    def test_waits_until_macos_shows_it_closed(self) -> None:
        mac = _mac(_MOUNTED, _MOUNTED, _ATTACHED, _DETACHED)

        assert umount(_volume(), mac).success
        assert mac.changes() == [_UNMOUNT, _EJECT]

    def test_closes_one_that_looked_closed_at_first(self) -> None:
        mac = _mac(_DETACHED, *[_MOUNTED] * 6, _DETACHED)

        assert umount(_volume(), mac).success
        assert mac.changes() == [_UNMOUNT, _EJECT]

    def test_closes_one_that_two_more_readings_leave_out(self) -> None:
        mac = _mac(*[_DETACHED] * 3, *[_MOUNTED] * 4, _DETACHED)

        assert umount(_volume(), mac).success
        assert mac.changes() == [_UNMOUNT, _EJECT]

    def test_reports_one_that_macos_still_shows_as_open(self) -> None:
        # Each command says that it worked.
        result = umount(_volume(), _mac(_MOUNTED, _ATTACHED))

        assert result.failure_reason == UmountFailureKind.LOCK_FAILED
        assert result.failure is not None
        assert result.failure.step == LifecycleStep.LOCK

    def test_waits_for_a_busy_volume(self) -> None:
        busy = completed(1, stderr="disk4s2 was already dissented by PID 1 (mds)")
        mac = _mac(_MOUNTED, _DETACHED)
        mac.commands.on("diskutil", "unmount", returns=[busy, busy, completed()])

        assert umount(_volume(), mac).success
        assert mac.changes() == [_UNMOUNT, _UNMOUNT, _UNMOUNT, _EJECT]

    def test_goes_on_when_macos_unmounted_it_first(self) -> None:
        gone = completed(1, stderr="disk4s2 was already unmounted")
        mac = _mac(_MOUNTED, _DETACHED)
        mac.commands.on("diskutil", "unmount", returns=gone)

        assert umount(_volume(), mac).success
        assert mac.changes() == [_UNMOUNT, _EJECT]

    def test_reports_one_said_to_be_unmounted_that_stays_mounted(self) -> None:
        gone = completed(1, stderr="disk4s2 was already unmounted")
        mac = _mac(_MOUNTED)
        mac.commands.on("diskutil", "unmount", returns=gone)

        result = umount(_volume(), mac)

        assert result.failure_reason == UmountFailureKind.UNMOUNT_FAILED

    def test_waits_for_a_disk_that_a_program_has_open(self) -> None:
        # What diskutil says then, on macOS 27.3.
        busy = completed(1, stderr="Volume failed to eject")
        mac = _mac(_MOUNTED, _ATTACHED, _DETACHED)
        mac.commands.on("diskutil", "eject", returns=[busy, completed()])

        assert umount(_volume(), mac).success
        assert mac.changes() == [_UNMOUNT, _EJECT, _EJECT]

    def test_reports_a_volume_that_stays_busy(self) -> None:
        mac = _mac(_MOUNTED)
        mac.commands.on("diskutil", "unmount", returns=completed(1, "in use by zsh"))

        result = umount(_volume(), mac)

        assert result.failure_reason == UmountFailureKind.UNMOUNT_FAILED
        assert result.failure is not None
        assert result.failure.message == "in use by zsh"
        assert _EJECT not in mac.changes()

    def test_reports_an_image_that_stays_attached(self) -> None:
        mac = _mac(_MOUNTED)
        mac.commands.on("diskutil", "eject", returns=completed(1, stderr="no"))

        result = umount(_volume(), mac)

        assert result.failure_reason == UmountFailureKind.LOCK_FAILED


class TestCheck:
    def _check(
        self,
        mac: FakeMac,
        *,
        tools: MountToolCapabilities | None = None,
        observation: MountObservation | None = None,
    ) -> tuple[bool | None, bool | None, bool | None, MountFailureKind | None]:
        volume = _volume()
        caps = engine_for(volume).check(
            volume,
            {},
            tools=tools,
            observation=observation,
            run=mac,
        )
        return (
            caps.device_present,
            caps.unlocked,
            caps.mounted,
            caps.mount_failure_reason,
        )

    def test_reads_each_state(self) -> None:
        elsewhere = MountFailureKind.MOUNTED_ELSEWHERE
        assert self._check(_mac(_DETACHED)) == (True, False, False, None)
        assert self._check(_mac(_ATTACHED)) == (True, True, False, None)
        assert self._check(_mac(_MOUNTED)) == (True, True, True, None)
        assert self._check(_mac(_mounted_at("/x"))) == (True, True, True, elsewhere)

    def test_a_failed_probe_leaves_the_state_unknown(self) -> None:
        assert self._check(_mac(completed(1))) == (None, None, None, None)

    def test_probes_nothing_on_a_host_that_is_no_mac(self) -> None:
        mac = _mac(_MOUNTED)
        tools = MountToolCapabilities(has_diskutil=False)

        assert self._check(mac, tools=tools) == (None, None, None, None)
        assert mac.commands.commands == []

    def test_uses_what_the_mount_observed(self) -> None:
        mac = _mac()
        seen = MountObservation(device_present=True, unlocked=True, mounted=True)

        assert self._check(mac, observation=seen) == (True, True, True, None)
        assert mac.commands.commands == []


class TestUnencrypted:
    """An image whose config names no passphrase: attaching it is a step of its own."""

    _PLAIN = macos_volume(DiskImageMountConfig(image=_IMAGE))

    def test_attaches_then_mounts_without_asking_for_a_passphrase(self) -> None:
        def unexpected(passphrase_id: str) -> SecretStr:
            raise AssertionError(passphrase_id)

        mac = _mac(_DETACHED, _ATTACHED, _MOUNTED)

        result, found = mount(self._PLAIN, mac, unexpected)

        assert result.success, result
        assert (result.attached, result.unlocked, result.mounted) == (True, None, True)
        assert mac.changes() == [_ATTACH, _MOUNT]
        assert found == [FoundState(unlocked=None, mounted=False, attached=False)]

    def test_never_leaves_macos_without_a_passphrase(self) -> None:
        # An image that is encrypted after all would open a dialog.
        mac = _mac(_DETACHED, _ATTACHED, _MOUNTED)

        mount(self._PLAIN, mac)

        [attach] = [c for c in mac.commands.calls if c.cmd == _ATTACH]
        assert attach.stdin not in {None, ""}

    def test_an_image_that_is_encrypted_after_all(self) -> None:
        mac = _mac(_DETACHED)
        mac.commands.on(
            *("diskutil", "image"),
            returns=completed(1, stderr="Error: Incorrect passphrase\n"),
        )

        result, _ = mount(self._PLAIN, mac)

        assert result.failure_reason == MountFailureKind.PASSPHRASE_ID_MISSING
        assert mac.changes() == [_ATTACH]

    def test_an_image_that_cannot_be_attached(self) -> None:
        mac = _mac(_DETACHED)
        mac.commands.on("diskutil", "image", returns=completed(1, stderr="corrupt"))

        result, _ = mount(self._PLAIN, mac)

        assert result.failure_reason == MountFailureKind.ATTACH_FAILED
        assert result.failure is not None
        assert result.failure.step == LifecycleStep.ATTACH
        assert result.failure.message == "corrupt"

    def test_an_attached_image_without_a_device(self) -> None:
        result, _ = mount(self._PLAIN, _mac(_DETACHED))

        assert result.failure_reason == MountFailureKind.ATTACH_FAILED

    def test_unmounts_then_detaches(self) -> None:
        mac = _mac(_MOUNTED, _DETACHED)

        assert umount(self._PLAIN, mac).success
        assert mac.changes() == [_UNMOUNT, _EJECT]

    def test_leaves_what_was_found_attached(self) -> None:
        mac = _mac(_MOUNTED, _ATTACHED)
        goal = plan_umount(
            UmountPolicy.RESTORE,
            FoundState(unlocked=None, mounted=False, attached=True),
        )

        assert umount(self._PLAIN, mac, goal).kept == KeepReason.FOUND_ATTACHED
        assert mac.changes() == [_UNMOUNT]

    def test_reports_an_image_that_stays_attached(self) -> None:
        mac = _mac(_MOUNTED)
        mac.commands.on("diskutil", "eject", returns=completed(1, stderr="no"))

        result = umount(self._PLAIN, mac)

        assert result.failure_reason == UmountFailureKind.DETACH_FAILED
        assert result.failure is not None
        assert result.failure.step == LifecycleStep.DETACH

    @pytest.mark.parametrize(
        ("state", "expected"),
        [
            (_DETACHED, (False, None, False)),
            (_ATTACHED, (True, None, False)),
            (_MOUNTED, (True, None, True)),
        ],
    )
    def test_reads_each_state(
        self,
        state: subprocess.CompletedProcess[str],
        expected: tuple[bool | None, bool | None, bool | None],
    ) -> None:
        caps = engine_for(self._PLAIN).check(
            self._PLAIN,
            {},
            tools=None,
            observation=None,
            run=_mac(state),
        )

        assert caps.device_present is True
        assert (caps.attached, caps.unlocked, caps.mounted) == expected


def test_an_image_reached_through_a_link_is_the_same_image(tmp_path: Path) -> None:
    image = tmp_path / "real.dmg"
    image.touch()
    link = tmp_path / "link.dmg"
    link.symlink_to(image)
    attached = {
        "image-path": str(image.resolve()),
        "system-entities": [_DISK, {**_VOLUME, "mount-point": "/Volumes/docs"}],
    }
    volume = macos_volume(DiskImageMountConfig(image=str(link), passphrase_id="docs"))

    result, _ = mount(volume, _mac(plist({"images": [attached]})))

    assert result.effective_path == "/Volumes/docs"


def test_an_image_that_another_program_is_attaching_is_left_out() -> None:
    # An entity without a device: seen when images were attached at the same time.
    attaching = {
        "image-path": "/Users/me/other.dmg",
        "system-entities": [{"content-hint": "Apple_HFS"}],
    }
    mac = _mac(plist({"images": [attaching]}), _ATTACHED, _MOUNTED)

    result, found = mount(_volume(), mac)

    assert result.success, result
    assert [(f.unlocked, f.mounted) for f in found] == [(False, False)]


def test_a_formatted_efi_partition_is_no_volume_of_the_image() -> None:
    commands = holding(
        {
            "/dev/disk4s1": {
                "Content": "EFI",
                "VolumeUUID": "0E239BC6-F960-3107-89CF-1C97F78BB46B",
                "VolumeName": "EFI",
                "FilesystemType": "msdos",
            },
            "/dev/disk4s2": {"VolumeUUID": _UUID, "VolumeName": "docs"},
        },
    ).on("hdiutil", returns=readings(_IMAGE, _DETACHED, _ATTACHED, _MOUNTED))

    result, _ = mount(_volume(), FakeMac(commands))

    assert result.success, result
    assert result.effective_path == "/Volumes/docs"


_PHOTOS = {"dev-entry": "/dev/disk4s3"}
_HELD = (ImageVolume("docs", _UUID), ImageVolume("photos", _PHOTOS_UUID))


def _with_two(*mounted: str) -> subprocess.CompletedProcess[str]:
    """Return the attached image with a second volume, those in *mounted* mounted."""
    entities = [
        {**entity, "mount-point": f"/Volumes/{name}"} if name in mounted else entity
        for name, entity in (("docs", _VOLUME), ("photos", _PHOTOS))
    ]
    image = {"image-path": _IMAGE, "system-entities": [_DISK, _EFI, *entities]}
    return plist({"images": [image]})


def _mac_with_two(
    *states: subprocess.CompletedProcess[str],
    locked: list[bool] | None = None,
) -> FakeMac:
    """Build a Mac with both, *locked* telling whether photos is, read after read."""
    commands = holding(
        {
            "/dev/disk4s2": {"VolumeUUID": _UUID, "VolumeName": "docs"},
            "/dev/disk4s3": [
                {"VolumeUUID": _PHOTOS_UUID, "VolumeName": "photos", "Locked": now}
                for now in locked or [False]
            ],
            "11111111-1111-1111-1111-111111111111": {"DeviceNode": "/dev/disk7s1"},
        },
    )
    return FakeMac(commands.on("hdiutil", returns=readings(_IMAGE, *states)))


class TestSeveralVolumes:
    """An image that holds more than one volume."""

    def _photos(self, **keys: str) -> LocalVolume:
        mount = {"image": _IMAGE, "volume-uuid": _PHOTOS_UUID.lower(), **keys}
        return macos_volume(DiskImageMountConfig.model_validate(mount))

    def test_mounts_the_one_with_the_uuid(self) -> None:
        mac = _mac_with_two(_DETACHED, _with_two("docs"), _with_two("docs", "photos"))

        result, _ = mount(self._photos(), mac)

        assert result.success, result
        assert result.effective_path == "/Volumes/photos"
        assert mac.changes() == [_ATTACH, ["diskutil", "mount", "/dev/disk4s3"]]

    def test_without_a_uuid_mounts_none(self) -> None:
        # Also when one is mounted: that is not this volume more than the other.
        mac = _mac_with_two(_with_two("docs"))

        result, _ = mount(_volume(None), mac)

        assert result.failure_reason is MountFailureKind.VOLUME_UUID_MISSING
        assert result.failure is not None
        assert result.failure.image_volumes == _HELD
        assert mac.changes() == []

    @pytest.mark.parametrize(
        ("uuid", "other_device"),
        [
            ("11111111-1111-1111-1111-111111111111", "/dev/disk7s1"),
            ("22222222-2222-2222-2222-222222222222", None),
        ],
    )
    def test_a_uuid_that_is_not_in_the_image(
        self,
        uuid: str,
        other_device: str | None,
    ) -> None:
        mac = _mac_with_two(_DETACHED, _with_two())

        result, _ = mount(self._photos(**{"volume-uuid": uuid}), mac)

        assert result.failure_reason is MountFailureKind.IMAGE_MISMATCH
        assert result.failure is not None
        assert result.failure.device_uuid == uuid
        assert result.failure.other_device == other_device
        assert result.failure.image_volumes == _HELD
        assert mac.changes() == [_ATTACH]

    def test_a_uuid_that_is_not_in_the_image_does_not_keep_it_attached(self) -> None:
        volume = self._photos(**{"volume-uuid": "22222222-2222-2222-2222-222222222222"})
        mac = _mac_with_two(_with_two(), _DETACHED)

        assert umount(volume, mac).success
        assert mac.changes() == [_EJECT]

    def test_a_locked_one_that_names_no_passphrase(self) -> None:
        mac = _mac_with_two(_DETACHED, _with_two(), locked=[True])

        result, _ = mount(self._photos(), mac)

        assert result.failure_reason is MountFailureKind.PASSPHRASE_ID_MISSING
        assert result.failure is not None
        assert result.failure.passphrase_key == "volume-passphrase-id"
        assert (result.attached, result.unlocked) == (True, False)
        assert mac.changes() == [_ATTACH]


_UNLOCK_PHOTOS = [
    *("diskutil", "apfs", "unlockVolume", "/dev/disk4s3"),
    *("-stdinpassphrase", "-nomount"),
]
_UMOUNT_PHOTOS = ["diskutil", "unmount", "/dev/disk4s3"]
_LOCK_PHOTOS = ["diskutil", "apfs", "lockVolume", "/dev/disk4s3"]


class TestEncryptedVolumeInAnImage:
    """An encrypted volume in an image, which is encrypted too or not."""

    def _volume(self, image_passphrase_id: str | None = None) -> LocalVolume:
        return macos_volume(
            DiskImageMountConfig(
                image=_IMAGE,
                passphrase_id=image_passphrase_id,
                volume_uuid=_PHOTOS_UUID,
                volume_passphrase_id="inner",
            ),
        )

    @pytest.mark.parametrize("outer", ["outer", None])
    def test_attaches_unlocks_then_mounts(self, outer: str | None) -> None:
        mac = _mac_with_two(
            *(_DETACHED, _with_two(), _with_two(), _with_two("photos")),
            locked=[True, False, False],
        )

        result, found = mount(
            self._volume(outer),
            mac,
            lambda id_: SecretStr(f"the {id_} one"),
        )

        assert result.success, result
        assert (result.attached, result.unlocked, result.mounted) == (True, True, True)
        assert found == [FoundState(unlocked=False, mounted=False, attached=False)]
        assert mac.changes() == [
            _ATTACH,
            _UNLOCK_PHOTOS,
            ["diskutil", "mount", "/dev/disk4s3"],
        ]
        [attach] = [c for c in mac.commands.calls if c.cmd == _ATTACH]
        [unlock] = [c for c in mac.commands.calls if c.cmd == _UNLOCK_PHOTOS]
        assert unlock.stdin == "the inner one"
        assert (attach.stdin == "the outer one") is (outer is not None)

    def test_one_left_out_after_the_unlock_is_not_attached_again(self) -> None:
        mac = _mac_with_two(
            *(_DETACHED, _with_two(), _DETACHED, _with_two(), _with_two("photos")),
            locked=[True, False],
        )

        result, _ = mount(self._volume(), mac)

        assert result.success, result
        assert mac.changes() == [
            _ATTACH,
            _UNLOCK_PHOTOS,
            ["diskutil", "mount", "/dev/disk4s3"],
        ]

    def test_a_wrong_passphrase_of_the_volume(self) -> None:
        mac = _mac_with_two(_DETACHED, _with_two(), locked=[True])
        mac.commands.on("diskutil", "apfs", returns=completed(1, stderr="incorrect"))

        result, _ = mount(self._volume("outer"), mac)

        assert result.failure_reason is MountFailureKind.UNLOCK_FAILED
        assert (result.attached, result.unlocked) == (True, False)

    def test_a_wrong_passphrase_of_the_image(self) -> None:
        mac = _mac_with_two(_DETACHED)
        mac.commands.on("diskutil", "image", returns=completed(1, stderr="incorrect"))

        result, _ = mount(self._volume("outer"), mac)

        assert result.failure_reason is MountFailureKind.UNLOCK_FAILED
        assert (result.attached, result.unlocked) == (False, False)
        assert mac.changes() == [_ATTACH]

    def test_one_that_stays_locked_is_unlocked_once(self) -> None:
        mac = _mac_with_two(_with_two(), locked=[True])

        result, _ = mount(self._volume(), mac)

        assert result.failure_reason is MountFailureKind.UNLOCK_FAILED
        assert mac.changes() == [_UNLOCK_PHOTOS]

    def test_unmounts_locks_then_detaches(self) -> None:
        mac = _mac_with_two(_with_two("photos"), _DETACHED)

        assert umount(self._volume(), mac).success
        assert mac.changes() == [_UMOUNT_PHOTOS, _LOCK_PHOTOS, _EJECT]

    def test_one_that_macos_locked_is_no_failure(self) -> None:
        mac = _mac_with_two(
            *(_with_two("photos"), _with_two(), _DETACHED),
            locked=[False, True],
        )
        mac.commands.on("diskutil", "apfs", returns=completed(1, stderr="is locked"))

        assert umount(self._volume(), mac).success
        assert mac.changes() == [_UMOUNT_PHOTOS, _LOCK_PHOTOS, _EJECT]

    def test_is_locked_when_the_image_stays_attached(self) -> None:
        mounted = (_with_two("docs", "photos"), _with_two("docs"))
        mac = _mac_with_two(*mounted, locked=[False, True])

        assert umount(self._volume(), mac).kept is KeepReason.IMAGE_IN_USE
        assert mac.changes() == [_UMOUNT_PHOTOS, _LOCK_PHOTOS]
