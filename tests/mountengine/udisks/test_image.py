"""Tests for how the udisks engine attaches and detaches a disk image."""

import subprocess

import pytest
from pydantic import SecretStr

from nbkp.config import LocalVolume, LuksEncryptionConfig, UdisksMountConfig, VolumeSlug
from nbkp.mountengine.restore import (
    UMOUNT_AND_LOCK,
    FoundState,
    KeepReason,
    UmountGoal,
)
from nbkp.mountengine.results import (
    LifecycleFailure,
    LifecycleStep,
    MountFailureKind,
    MountResult,
    UmountFailureKind,
    UmountResult,
)
from nbkp.mountengine.udisks.checks import check_mount_capabilities
from nbkp.mountengine.udisks.detection import resolve_effective_path
from nbkp.mountengine.udisks.device import LoopDevice
from nbkp.mountengine.udisks.image import ImageState, ImageStateKind
from nbkp.mountengine.udisks.lifecycle import mount_volume, umount_volume
from tests.fakes import FakeCommandRunner, completed

_IMAGE = "/srv/docs.img"
_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_LOOP = "/dev/loop0"
_COPY = "/dev/loop7"

_MISSING = completed(0)
_UNSEARCHABLE = completed(0, "unsearchable /srv/my private\n")
_DETACHED = completed(0, "image\n")
_ATTACHED = completed(0, f"uuid {_LOOP}\nimage\nloop {_LOOP}\n")
_UNLINKED = completed(0, f"image\nloop {_LOOP}\n")
_COPY_ATTACHED = completed(0, f"uuid {_COPY}\nimage\n")
_PARTITION_ATTACHED = completed(0, f"uuid {_LOOP}p2\nimage\nloop {_LOOP}\n")
_BOTH_ATTACHED = completed(0, f"uuid {_COPY}\nimage\nloop {_LOOP}\n")

# Its drive was pulled out: the kernel then gives the path from the root of the drive.
_LEFT_OVER = completed(0, f"uuid {_LOOP}\nleft-over {_LOOP}\n")
_LEFT_OVER_BESIDE = completed(0, f"uuid {_LOOP}\nimage\nleft-over {_LOOP}\n")

_LUKS_LOCKED = completed(0, "loop0 loop\n")
_LUKS_UNLOCKED = completed(0, f"loop0 loop\nluks-{_UUID} crypt\n")
_NOT_MOUNTED = completed(1)
_MOUNTED = completed(0, f"/dev/mapper/luks-{_UUID} /mnt/docs\n")


def _mount_config(*, encrypted: bool = True) -> UdisksMountConfig:
    return UdisksMountConfig(
        device_uuid=_UUID,
        image=_IMAGE,
        encryption=LuksEncryptionConfig(passphrase_id="docs") if encrypted else None,
    )


def _volume(path: str | None = "/mnt/docs", *, encrypted: bool = True) -> LocalVolume:
    return LocalVolume(slug="docs", path=path, mount=_mount_config(encrypted=encrypted))


def _host(*states: subprocess.CompletedProcess[str]) -> FakeCommandRunner:
    """Return a host whose image is in each of *states*, one after the other."""
    return FakeCommandRunner().on("sh", returns=list(states))


def _mount(
    run: FakeCommandRunner,
    found: list[FoundState] | None = None,
    *,
    encrypted: bool = True,
) -> MountResult:
    return mount_volume(
        _volume(encrypted=encrypted),
        _mount_config(encrypted=encrypted),
        {},
        lambda _: SecretStr("secret"),
        on_found=(found if found is not None else []).append,
        run=run,
        sleep=lambda _: None,
    )


def _umount(
    run: FakeCommandRunner,
    goal: UmountGoal = UMOUNT_AND_LOCK,
) -> UmountResult:
    return umount_volume(
        _volume(),
        _mount_config(),
        {},
        goal=goal,
        run=run,
        sleep=lambda _: None,
    )


def _udisks_steps(run: FakeCommandRunner) -> list[str]:
    return [cmd[1] for cmd in run.commands_starting_with("udisksctl")]


@pytest.mark.parametrize(
    ("exists", "loops", "uuid_device", "kind"),
    [
        (False, (), None, ImageStateKind.MISSING),
        (False, (), _COPY, ImageStateKind.MISSING),
        (True, (), None, ImageStateKind.DETACHED),
        (True, (LoopDevice(_LOOP),), _LOOP, ImageStateKind.ATTACHED),
        (True, (LoopDevice(_LOOP), LoopDevice(_COPY)), _COPY, ImageStateKind.ATTACHED),
        (True, (LoopDevice(_LOOP),), f"{_LOOP}p2", ImageStateKind.ATTACHED),
        (True, (LoopDevice(_LOOP),), f"{_LOOP}0p2", ImageStateKind.MISMATCHED),
        (True, (LoopDevice(_LOOP),), None, ImageStateKind.MISMATCHED),
        (True, (LoopDevice(_LOOP),), _COPY, ImageStateKind.MISMATCHED),
        (True, (), _COPY, ImageStateKind.MISMATCHED),
        # Its path can still be known, though its drive is gone.
        (False, (LoopDevice(_LOOP),), _LOOP, ImageStateKind.MISSING),
    ],
)
def test_state_kind(
    exists: bool,  # noqa: FBT001 -- parametrized
    loops: tuple[LoopDevice, ...],
    uuid_device: str | None,
    kind: ImageStateKind,
) -> None:
    state = ImageState(exists=exists, loops=loops, uuid_device=uuid_device)
    assert state.kind is kind


def test_an_image_without_a_uuid_is_attached_once_it_has_a_device() -> None:
    state = ImageState(exists=True, loops=(LoopDevice(_LOOP),), has_uuid=False)
    assert state.kind is ImageStateKind.ATTACHED


class TestADriveThatWasPulledOut:
    @pytest.mark.parametrize(
        ("state", "reason"),
        [
            (_LEFT_OVER, MountFailureKind.DEVICE_NOT_PRESENT),
            (_LEFT_OVER_BESIDE, MountFailureKind.IMAGE_LEFT_OPEN),
        ],
        ids=["still-out", "plugged-in-again"],
    )
    def test_what_it_left_open_is_not_mounted(
        self,
        state: subprocess.CompletedProcess[str],
        reason: MountFailureKind,
    ) -> None:
        run = _host(state)
        found: list[FoundState] = []
        assert _mount(run, found).failure_reason is reason
        assert _udisks_steps(run) == []
        assert found == []

    @pytest.mark.parametrize("state", [_LEFT_OVER, _LEFT_OVER_BESIDE])
    def test_what_it_left_open_is_closed(
        self,
        state: subprocess.CompletedProcess[str],
    ) -> None:
        run = (
            _host(state, state, _MISSING)
            .on("lsblk", returns=_LUKS_UNLOCKED)
            .on("findmnt", returns=_MOUNTED)
        )
        assert _umount(run).success
        assert _udisks_steps(run) == ["unmount", "lock", "loop-delete"]

    @pytest.mark.parametrize(
        ("state", "present", "reason"),
        [
            (_LEFT_OVER, False, None),
            (_LEFT_OVER_BESIDE, True, MountFailureKind.IMAGE_LEFT_OPEN),
        ],
    )
    def test_what_it_left_open_is_shown(
        self,
        state: subprocess.CompletedProcess[str],
        present: bool,  # noqa: FBT001 -- parametrized
        reason: MountFailureKind | None,
    ) -> None:
        caps = check_mount_capabilities(
            _volume(path=None),
            _mount_config(),
            None,
            {},
            run=_host(state)
            .on("lsblk", returns=_LUKS_UNLOCKED)
            .on("findmnt", returns=_MOUNTED),
        )
        assert caps.device_present is present
        assert (caps.attached, caps.unlocked, caps.mounted) == (True, True, True)
        assert caps.mount_failure_reason is reason


class TestMount:
    def test_attaches_then_unlocks_and_mounts(self) -> None:
        run = (
            _host(_DETACHED, _ATTACHED)
            .on("lsblk", returns=[_LUKS_LOCKED, _LUKS_UNLOCKED])
            .on("findmnt", returns=[_NOT_MOUNTED, _MOUNTED])
        )
        found: list[FoundState] = []
        result = _mount(run, found)
        assert result.success
        assert (result.attached, result.unlocked, result.mounted) == (True, True, True)
        assert _udisks_steps(run) == ["loop-setup", "unlock", "mount"]
        assert found[0] == FoundState(unlocked=False, mounted=False, attached=False)
        assert run.commands_starting_with("udisksctl", "loop-setup") == [
            ["udisksctl", "loop-setup", "--file", _IMAGE, "--no-user-interaction"],
        ]

    def test_mounts_a_partition_of_the_image(self) -> None:
        run = (
            _host(_DETACHED, _PARTITION_ATTACHED)
            .on("lsblk", returns=_LUKS_LOCKED)
            .on("findmnt", returns=[_NOT_MOUNTED, _MOUNTED])
            .on("udisksctl", "unlock", returns=completed(0, "Unlocked x as /dev/dm-0."))
        )
        result = _mount(run)
        assert result.success, result
        assert _udisks_steps(run) == ["loop-setup", "unlock", "mount"]

    def test_an_unencrypted_image_needs_no_unlock(self) -> None:
        run = _host(_DETACHED, _ATTACHED).on(
            "findmnt",
            "--source",
            returns=[_NOT_MOUNTED, _MOUNTED],
        )
        found: list[FoundState] = []
        result = _mount(run, found, encrypted=False)
        assert result.success
        assert _udisks_steps(run) == ["loop-setup", "mount"]
        assert found[0] == FoundState(unlocked=None, mounted=False, attached=False)

    def test_an_attached_image_is_not_attached_again(self) -> None:
        run = (
            _host(_ATTACHED)
            .on("lsblk", returns=_LUKS_LOCKED)
            .on("findmnt", returns=[_NOT_MOUNTED, _MOUNTED])
            .on("udisksctl", "unlock", returns=completed(0, "Unlocked x as /dev/dm-0."))
        )
        found: list[FoundState] = []
        assert _mount(run, found).success
        assert _udisks_steps(run) == ["unlock", "mount"]
        assert found[0] == FoundState(unlocked=False, mounted=False, attached=True)

    def test_waits_for_udev_to_link_the_uuid(self) -> None:
        run = _host(_DETACHED, _UNLINKED, _UNLINKED, _ATTACHED).on(
            "findmnt",
            returns=_MOUNTED,
        )
        assert _mount(run, encrypted=False).success
        assert _udisks_steps(run) == ["loop-setup"]

    @pytest.mark.parametrize("states", [[_DETACHED, _ATTACHED], [_ATTACHED]])
    def test_waits_for_a_link_that_udev_makes_again(
        self,
        states: list[subprocess.CompletedProcess[str]],
    ) -> None:
        run = (
            _host(*states)
            .on("test", "-e", returns=[completed(1), completed(1), completed(0)])
            .on("findmnt", returns=_MOUNTED)
        )
        result = _mount(run, encrypted=False)
        assert result.success, result
        assert len(run.commands_starting_with("test", "-e")) == 3

    def test_a_link_that_does_not_come_back_is_a_missing_device(self) -> None:
        run = _host(_DETACHED, _ATTACHED).on("test", "-e", returns=completed(1))
        result = _mount(run)
        assert result.failure_reason is MountFailureKind.DEVICE_NOT_PRESENT
        assert result.failure == LifecycleFailure(device_uuid=_UUID)
        assert result.attached is True
        assert _udisks_steps(run) == ["loop-setup"]

    def test_a_missing_image_is_not_attached(self) -> None:
        run = _host(_MISSING)
        found: list[FoundState] = []
        result = _mount(run, found)
        assert result.failure_reason is MountFailureKind.DEVICE_NOT_PRESENT
        assert result.failure == LifecycleFailure(image=_IMAGE)
        assert result.device_present is False
        assert _udisks_steps(run) == []
        assert found == []

    def test_an_image_that_cannot_be_looked_for_is_not_missing(self) -> None:
        run = _host(_UNSEARCHABLE)
        result = _mount(run)
        assert result.failure_reason is MountFailureKind.IMAGE_UNREADABLE
        assert result.failure == LifecycleFailure(
            image=_IMAGE,
            directory="/srv/my private",
        )
        assert result.device_present is None
        assert _udisks_steps(run) == []

    def test_an_image_without_the_uuid_is_not_mounted(self) -> None:
        run = _host(_DETACHED, _UNLINKED)
        result = _mount(run)
        assert result.failure_reason is MountFailureKind.IMAGE_MISMATCH
        assert result.failure == LifecycleFailure(image=_IMAGE, device_uuid=_UUID)
        assert result.attached is True
        assert _udisks_steps(run) == ["loop-setup"]

    @pytest.mark.parametrize("state", [_COPY_ATTACHED, _BOTH_ATTACHED])
    def test_a_copy_of_the_image_is_never_mounted(
        self,
        state: subprocess.CompletedProcess[str],
    ) -> None:
        run = _host(state)
        result = _mount(run)
        assert result.failure_reason is MountFailureKind.IMAGE_MISMATCH
        assert result.failure is not None
        assert result.failure.other_device == _COPY
        assert _udisks_steps(run) == []

    @pytest.mark.parametrize(
        ("stderr", "reason"),
        [
            ("Error opening (rw) file: denied", MountFailureKind.ATTACH_FAILED),
            ("NotAuthorizedCanObtain: Not auth", MountFailureKind.NOT_AUTHORIZED),
            ("Error looking up object for device", MountFailureKind.ATTACH_FAILED),
        ],
    )
    def test_a_failed_attach_is_not_tried_again(
        self,
        stderr: str,
        reason: MountFailureKind,
    ) -> None:
        run = _host(_DETACHED).on("udisksctl", returns=completed(1, stderr=stderr))
        result = _mount(run)
        assert result.failure_reason is reason
        assert result.failure is not None
        assert result.failure.step is LifecycleStep.ATTACH
        assert result.attached is False
        assert _udisks_steps(run) == ["loop-setup"]

    def test_tries_again_when_another_program_took_the_loop_device(self) -> None:
        taken = completed(
            1,
            stderr="Error setting up loop device for /srv/docs.img: Failed to associate"
            " the /dev/loop0 device with the file descriptor: Device or resource busy",
        )
        run = (
            _host(_DETACHED, _ATTACHED)
            .on("udisksctl", "loop-setup", returns=[taken, taken, completed(0)])
            .on("lsblk", returns=_LUKS_UNLOCKED)
            .on("findmnt", returns=_MOUNTED)
        )
        assert _mount(run).success
        assert _udisks_steps(run) == ["loop-setup"] * 3

    def test_an_unreadable_state_attaches_nothing(self) -> None:
        run = _host(completed(1, stderr="boom"))
        result = _mount(run)
        assert result.failure_reason is MountFailureKind.PROBE_FAILED
        assert _udisks_steps(run) == []


class TestUmount:
    def test_detaches_last(self) -> None:
        run = (
            _host(_ATTACHED, _ATTACHED, _DETACHED)
            .on("lsblk", returns=_LUKS_UNLOCKED)
            .on("findmnt", returns=_MOUNTED)
        )
        assert _umount(run).success
        assert _udisks_steps(run) == ["unmount", "lock", "loop-delete"]
        assert run.commands_starting_with("udisksctl", "loop-delete") == [
            ["udisksctl", "loop-delete", "-b", _LOOP, "--no-user-interaction"],
        ]

    def test_an_image_found_attached_is_left_attached(self) -> None:
        run = (
            _host(_ATTACHED)
            .on("lsblk", returns=_LUKS_UNLOCKED)
            .on("findmnt", returns=_MOUNTED)
        )
        goal = UmountGoal(unmount=True, lock=True, detach=False)
        assert _umount(run, goal).success
        assert _udisks_steps(run) == ["unmount", "lock"]

    def test_a_failed_lock_leaves_the_image_attached(self) -> None:
        run = (
            _host(_ATTACHED)
            .on("lsblk", returns=_LUKS_UNLOCKED)
            .on("findmnt", returns=_NOT_MOUNTED)
            .on("udisksctl", "lock", returns=completed(1, stderr="busy"))
        )
        result = _umount(run)
        assert result.failure_reason is UmountFailureKind.LOCK_FAILED
        assert _udisks_steps(run) == ["lock"]

    @pytest.mark.parametrize("state", [_DETACHED, _MISSING, _COPY_ATTACHED])
    def test_a_detached_image_needs_nothing(
        self,
        state: subprocess.CompletedProcess[str],
    ) -> None:
        run = _host(state)
        assert _umount(run).success
        assert _udisks_steps(run) == []

    def test_only_the_image_is_detached_when_a_copy_has_the_uuid(self) -> None:
        run = _host(_BOTH_ATTACHED, _BOTH_ATTACHED, _COPY_ATTACHED)
        assert _umount(run).success
        assert [c[3] for c in run.commands_starting_with("udisksctl")] == [_LOOP]

    def test_an_image_still_in_use_is_a_failure(self) -> None:
        """Udisks reports a success for it, and detaches it later."""
        run = _host(_ATTACHED)
        result = _umount(run)
        assert result.failure_reason is UmountFailureKind.DETACH_FAILED
        assert result.failure == LifecycleFailure(
            step=LifecycleStep.DETACH,
            image=_IMAGE,
        )

    def test_an_image_detached_meanwhile_is_a_success(self) -> None:
        run = _host(_ATTACHED, _ATTACHED, _DETACHED).on(
            "udisksctl",
            "loop-delete",
            returns=completed(1, stderr="No such device or address"),
        )
        assert _umount(run).success

    def test_a_refused_detach_is_not_waited_for(self) -> None:
        run = _host(_ATTACHED).on(
            "udisksctl",
            "loop-delete",
            returns=completed(1, stderr="Not authorized to perform operation"),
        )
        result = _umount(run)
        assert result.failure_reason is UmountFailureKind.NOT_AUTHORIZED
        assert len(run.commands_starting_with("sh")) == 3

    @pytest.mark.parametrize(
        "held",
        ["part /dev/loop0p1 /run/media/me/my photos", "crypt /dev/mapper/x"],
    )
    def test_an_image_another_volume_uses_is_left_attached(self, held: str) -> None:
        in_use = completed(0, f"{_ATTACHED.stdout}holds loop {_LOOP}\nholds {held}\n")
        run = _host(_ATTACHED, in_use)
        assert _umount(run) == UmountResult(
            VolumeSlug("docs"),
            success=True,
            kept=KeepReason.IMAGE_IN_USE,
        )
        assert _udisks_steps(run) == []


class TestCheck:
    @pytest.mark.parametrize(
        ("state", "present", "attached", "reason"),
        [
            (_MISSING, False, False, None),
            (_DETACHED, True, False, None),
            (_COPY_ATTACHED, True, False, MountFailureKind.IMAGE_MISMATCH),
            (_UNLINKED, True, True, MountFailureKind.IMAGE_MISMATCH),
        ],
    )
    def test_state_of_an_image_that_is_not_usable(
        self,
        state: subprocess.CompletedProcess[str],
        present: bool,  # noqa: FBT001 -- parametrized
        attached: bool,  # noqa: FBT001 -- parametrized
        reason: MountFailureKind | None,
    ) -> None:
        caps = check_mount_capabilities(
            _volume(path=None),
            _mount_config(),
            None,
            {},
            run=_host(state),
        )
        assert (caps.device_present, caps.attached) == (present, attached)
        assert (caps.unlocked, caps.mounted) == (False, False)
        assert caps.mount_failure_reason is reason

    def test_says_what_else_is_mounted_from_the_image(self) -> None:
        mounts = (
            f"holds loop {_LOOP}\n"
            f"holds part {_LOOP}p1 /mnt/a\n"
            "holds crypt /dev/mapper/photos /mnt/my photos\n"
        )
        caps = check_mount_capabilities(
            _volume(path=None),
            _mount_config(),
            None,
            {},
            run=_host(completed(0, f"{_ATTACHED.stdout}{mounts}"))
            .on("lsblk", returns=_LUKS_LOCKED)
            .on("findmnt", returns=_NOT_MOUNTED),
        )
        assert caps.image_mountpoints == ("/mnt/a", "/mnt/my photos")

    def test_an_attached_image_is_read_as_a_drive_is(self) -> None:
        run = (
            _host(_ATTACHED)
            .on("lsblk", returns=_LUKS_UNLOCKED)
            .on("findmnt", returns=_MOUNTED)
        )
        caps = check_mount_capabilities(
            _volume(path=None),
            _mount_config(),
            None,
            {},
            run=run,
        )
        assert (caps.attached, caps.unlocked, caps.mounted) == (True, True, True)
        assert caps.effective_path == "/mnt/docs"

    def test_an_image_that_cannot_be_looked_for_is_unknown(self) -> None:
        caps = check_mount_capabilities(
            _volume(path=None),
            _mount_config(),
            None,
            {},
            run=_host(_UNSEARCHABLE),
        )
        assert (caps.device_present, caps.attached, caps.mounted) == (None, None, None)
        assert caps.mount_failure_reason is MountFailureKind.IMAGE_UNREADABLE

    def test_an_unreadable_state_is_unknown(self) -> None:
        caps = check_mount_capabilities(
            _volume(path=None),
            _mount_config(),
            None,
            {},
            run=_host(completed(1, stderr="boom")),
        )
        assert (caps.device_present, caps.attached, caps.mounted) == (None, None, None)

    def test_the_mountpoint_of_a_copy_is_not_the_volumes(self) -> None:
        run = _host(_COPY_ATTACHED).on("findmnt", returns=_MOUNTED)
        path = resolve_effective_path(_volume(path=None), _mount_config(), {}, run=run)
        assert path is None
