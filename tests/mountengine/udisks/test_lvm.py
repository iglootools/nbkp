"""Tests for how the udisks engine opens and closes what is in LVM."""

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
from nbkp.mountengine.udisks.checks import (
    check_mount_capabilities,
    fstab_source_matches,
)
from nbkp.mountengine.udisks.commands import (
    build_activate_command,
    build_deactivate_command,
)
from nbkp.mountengine.udisks.device import LogicalVolumeDevice
from nbkp.mountengine.udisks.lifecycle import mount_volume, umount_volume
from tests.fakes import FakeCommandRunner, Response, completed

_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_DOCS = LogicalVolumeDevice("back-up", "my-docs")
_MOUNT = UdisksMountConfig(
    device_uuid=_UUID,
    encryption=LuksEncryptionConfig(passphrase_id="docs"),
    logical_volume="back-up/my-docs",
)
_VOLUME = LocalVolume(slug="docs", mount=_MOUNT)

_CRYPT = "sdb1 part\nluks-x crypt\n"
_LOCKED = completed(0, "sdb1 part\n")
_INACTIVE = completed(0, _CRYPT)
_ACTIVE = completed(0, f"{_CRYPT}back--up-my--docs lvm\n")
_MOUNTED = completed(0, f"{_CRYPT}back--up-my--docs lvm /mnt/my docs\n")
_THIN = completed(
    0,
    f"{_CRYPT}back--up-my--docs lvm\n"
    "back--up-pool_tmeta lvm\nback--up-pool-tpool lvm\nback--up-pool lvm\n"
    "back--up-thin lvm\nback--up-pool_tdata lvm\nback--up-pool-tpool lvm\n"
    "back--up-pool lvm\nback--up-thin lvm\n",
)
_OTHER_MOUNTED = completed(0, f"{_CRYPT}back--up-my--docs lvm\nback--up-b lvm /b\n")
_NO_OBJECT = completed(1, stderr="Call failed: Object does not exist at path “/x”")
_ATTACHED = completed(0, "image\nloop /dev/loop0\n")
_REFUSED = completed(1, stderr="Call failed: Not authorized to perform operation")


def _host(
    *,
    container: Response | list[Response],
    mountpoint: Response | None = None,
) -> FakeCommandRunner:
    """Return a host whose container is in each of the states, one after the other."""
    unlocked = completed(0, "Unlocked /dev/sdb1 as /dev/dm-0.")
    return (
        FakeCommandRunner()
        .on("lsblk", returns=container)
        .on("findmnt", returns=mountpoint or completed(1))
        .on("udisksctl", "unlock", returns=unlocked)
    )


def _mount(
    run: FakeCommandRunner,
    found: list[FoundState] | None = None,
) -> MountResult:
    return mount_volume(
        _VOLUME,
        _MOUNT,
        {},
        lambda _: SecretStr("secret"),
        on_found=(found if found is not None else []).append,
        run=run,
        sleep=lambda _: None,
    )


def _umount(run: FakeCommandRunner) -> UmountResult:
    return umount_volume(_VOLUME, _MOUNT, {}, run=run, sleep=lambda _: None)


def _actions(run: FakeCommandRunner) -> list[str]:
    """Return what udisks was asked to do, in order."""
    return [
        cmd[1] if cmd[0] == "udisksctl" else cmd[7]
        for cmd in run.commands
        if cmd[0] in {"udisksctl", "busctl"}
    ]


@pytest.mark.parametrize(
    ("mapper_name", "device"),
    [
        ("vg-lv", LogicalVolumeDevice("vg", "lv")),
        ("back--up-my--docs", _DOCS),
        ("vg_1-lv.a+b", LogicalVolumeDevice("vg_1", "lv.a+b")),
        ("vg---lv", LogicalVolumeDevice("vg-", "lv")),
        ("vg-pool-tpool", None),
        ("vg-pool_tmeta", None),
        ("vg-raid_rimage_0", None),
        ("luks", None),
    ],
)
def test_reads_a_mapper_name(
    mapper_name: str,
    device: LogicalVolumeDevice | None,
) -> None:
    assert LogicalVolumeDevice.from_mapper_name(mapper_name) == device
    if device is not None:
        assert device.mapper_name == mapper_name


def test_commands_name_the_object_as_udisks_does_and_never_ask() -> None:
    device = LogicalVolumeDevice("back-up_v", "my.docs")
    for command, method in (
        (build_activate_command(device), "Activate"),
        (build_deactivate_command(device), "Deactivate"),
    ):
        assert "/org/freedesktop/UDisks2/lvm/back_2dup_v/my_2edocs" in command
        assert "--allow-interactive-authorization=no" in command
        assert command[-6:] == [
            *(method, "a{sv}", "1", "auth.no_user_interaction", "b", "true"),
        ]


class TestMount:
    def test_unlocks_then_mounts_what_the_host_activated(self) -> None:
        run = _host(container=[_LOCKED, _ACTIVE])
        found: list[FoundState] = []

        result = _mount(run, found)

        assert result.success
        assert (result.unlocked, result.mounted) == (True, True)
        assert result.cleartext_device == "/dev/mapper/back--up-my--docs"
        assert _actions(run) == ["EnableModule", "unlock", "mount"]
        assert found[0] == FoundState(unlocked=False, mounted=False)
        [mount] = run.commands_starting_with("udisksctl", "mount")
        assert mount[3] == _DOCS.path

    def test_activates_one_that_is_not_active(self) -> None:
        run = _host(container=[_INACTIVE, _INACTIVE, _ACTIVE])
        assert _mount(run).success
        assert _actions(run) == ["EnableModule", "Activate", "mount"]

    def test_waits_for_udisks_to_know_it(self) -> None:
        run = _host(container=[_LOCKED, _INACTIVE, _ACTIVE]).on(
            "busctl",
            returns=[completed(), _NO_OBJECT, _NO_OBJECT, completed()],
        )
        assert _mount(run).success
        assert _actions(run).count("Activate") == 3

    def test_nothing_is_unlocked_without_the_module(self) -> None:
        """It could not be locked again."""
        error = "Call failed: Error initializing module 'lvm2': cannot open"
        run = _host(container=_LOCKED).on("busctl", returns=completed(1, stderr=error))
        found: list[FoundState] = []

        result = _mount(run, found)

        assert result.failure_reason is MountFailureKind.TOOL_NOT_AVAILABLE
        assert result.failure is not None
        assert result.failure.tool == "udisks2-lvm2"
        assert result.unlocked is False
        assert _actions(run) == ["EnableModule"]
        assert found == []

    def test_one_that_does_not_exist(self) -> None:
        others = completed(0, f"{_CRYPT}back--up-b lvm\n")
        run = _host(container=[_LOCKED, others]).on(
            "busctl",
            returns=[completed(), *[_NO_OBJECT] * 20],
        )
        result = _mount(run)
        assert result.failure_reason is MountFailureKind.LOGICAL_VOLUME_NOT_FOUND
        assert result.unlocked is True
        assert result.failure == LifecycleFailure(
            logical_volume="back-up/my-docs",
            logical_volumes=("back-up/b",),
        )

    def test_a_refused_activation(self) -> None:
        run = _host(container=[_LOCKED, _INACTIVE]).on(
            "busctl",
            returns=[completed(), _REFUSED],
        )
        result = _mount(run)
        assert result.failure_reason is MountFailureKind.NOT_AUTHORIZED
        assert result.failure is not None
        assert result.failure.step is LifecycleStep.ACTIVATE


class TestUmount:
    def test_deactivates_all_before_locking(self) -> None:
        """A thin volume before its pool, and nothing that is internal to LVM."""
        run = _host(
            container=_THIN,
            mountpoint=completed(0, f"{_DOCS.path} /mnt/docs\n"),
        )
        assert _umount(run) == UmountResult(
            volume_slug=VolumeSlug("docs"),
            success=True,
        )
        assert _actions(run) == [
            *("unmount", "EnableModule"),
            *("Deactivate", "Deactivate", "Deactivate", "lock"),
        ]
        paths = [cmd[5] for cmd in run.commands_starting_with("busctl")][1:]
        assert [path.rpartition("/")[2] for path in paths] == [
            *("thin", "pool", "my_2ddocs"),
        ]

    def test_stays_unlocked_while_another_volume_is_mounted(self) -> None:
        run = _host(container=_OTHER_MOUNTED)
        result = _umount(run)
        assert result.success
        assert result.kept is KeepReason.CONTAINER_IN_USE
        assert _actions(run) == []

    def test_its_own_mount_does_not_keep_it_unlocked(self) -> None:
        run = _host(container=_MOUNTED)
        assert _umount(run).kept is None
        assert _actions(run)[-1] == "lock"

    def test_is_locked_when_the_volume_is_not_in_it(self) -> None:
        run = _host(container=_INACTIVE)
        assert _umount(run).success
        assert _actions(run) == ["EnableModule", "lock"]

    def test_a_locked_container_needs_nothing(self) -> None:
        run = _host(container=_LOCKED)
        assert _umount(run).success
        assert _actions(run) == []

    def test_a_refused_deactivation_explains_the_failed_lock(self) -> None:
        run = (
            _host(container=_ACTIVE)
            .on("busctl", returns=[completed(), _REFUSED])
            .on("udisksctl", "lock", returns=completed(1, stderr="resource busy"))
        )
        result = _umount(run)
        assert result.failure_reason is UmountFailureKind.NOT_AUTHORIZED
        assert result.failure is not None
        assert result.failure.step is LifecycleStep.DEACTIVATE

    def test_a_failed_lock(self) -> None:
        busy = completed(1, stderr="resource busy")
        run = _host(container=_ACTIVE).on("udisksctl", "lock", returns=busy)
        result = _umount(run)
        assert result.failure_reason is UmountFailureKind.LOCK_FAILED
        assert result.failure is not None
        assert result.failure.step is LifecycleStep.LOCK

    def test_one_that_the_host_activates_late_is_deactivated_again(self) -> None:
        busy = completed(1, stderr="resource busy")
        run = _host(container=_ACTIVE)
        run.on("udisksctl", "lock", returns=[busy, completed()])
        assert _umount(run).success
        assert _actions(run) == [
            *("EnableModule", "Deactivate", "lock"),
            *("EnableModule", "Deactivate", "lock"),
        ]


class TestWithoutEncryption:
    """In a disk image, where the logical volumes keep it attached."""

    _MOUNT = UdisksMountConfig(image="/srv/d.img", logical_volume="back-up/my-docs")
    _VOLUME = LocalVolume(slug="docs", mount=_MOUNT)
    _LVM = "loop0 loop\nback--up-my--docs lvm"

    def _host(
        self,
        *lvm: str,
        image: Response | list[Response] = _ATTACHED,
    ) -> FakeCommandRunner:
        return (
            FakeCommandRunner()
            .on("sh", returns=image)
            .on("lsblk", returns=[completed(0, state) for state in lvm])
            .on("findmnt", returns=completed(1))
        )

    def test_is_mounted_without_unlocking(self) -> None:
        run = self._host("loop0 loop\n", self._LVM)
        found: list[FoundState] = []

        result = mount_volume(
            self._VOLUME,
            self._MOUNT,
            {},
            lambda _: pytest.fail("no passphrase"),
            on_found=found.append,
            run=run,
            sleep=lambda _: None,
        )

        assert result.success
        assert (result.unlocked, result.cleartext_device) == (None, None)
        assert _actions(run) == ["EnableModule", "Activate", "mount"]
        assert found == [FoundState(unlocked=None, mounted=False, attached=True)]

    def _umount(self, run: FakeCommandRunner, goal: UmountGoal) -> UmountResult:
        return umount_volume(
            self._VOLUME,
            self._MOUNT,
            {},
            goal=goal,
            run=run,
            sleep=lambda _: None,
        )

    def test_is_deactivated_to_detach_the_image(self) -> None:
        detached = completed(0, "image\n")
        run = self._host(self._LVM, image=[_ATTACHED, _ATTACHED, detached])
        assert self._umount(run, UMOUNT_AND_LOCK).success
        assert _actions(run) == ["EnableModule", "Deactivate", "loop-delete"]

    def test_one_that_the_host_activates_late_is_deactivated_again(self) -> None:
        """The host does so in the background, some time after the image is attached."""
        detached = completed(0, "image\n")
        # Read twice before it is detached, then for as long as nbkp waits.
        still_attached = [_ATTACHED] * 22
        run = self._host(self._LVM, image=[*still_attached, detached])
        assert self._umount(run, UMOUNT_AND_LOCK).success
        assert _actions(run) == [
            *("EnableModule", "Deactivate", "loop-delete"),
            *("EnableModule", "Deactivate", "loop-delete"),
        ]

    def test_an_image_that_something_else_uses_is_tried_once(self) -> None:
        run = self._host(self._LVM, self._LVM, "loop0 loop\n")
        result = self._umount(run, UMOUNT_AND_LOCK)
        assert result.failure_reason is UmountFailureKind.DETACH_FAILED
        assert _actions(run) == ["EnableModule", "Deactivate", "loop-delete"]

    def test_stays_active_in_an_image_that_stays_attached(self) -> None:
        run = self._host(self._LVM)
        goal = UmountGoal(unmount=True, lock=True, detach=False)
        assert self._umount(run, goal).success
        assert _actions(run) == []

    def test_keeps_the_image_while_another_volume_is_mounted(self) -> None:
        run = self._host(f"{self._LVM}\nback--up-b lvm /b\n")
        assert self._umount(run, UMOUNT_AND_LOCK).kept is KeepReason.IMAGE_IN_USE
        assert _actions(run) == []

    def test_a_refused_deactivation(self) -> None:
        run = self._host(self._LVM).on("busctl", returns=[completed(), _REFUSED])
        result = self._umount(run, UMOUNT_AND_LOCK)
        assert result.failure_reason is UmountFailureKind.NOT_AUTHORIZED
        assert result.failure is not None
        assert result.failure.step is LifecycleStep.DEACTIVATE

    def test_state(self) -> None:
        run = self._host(f"{self._LVM}\n")
        caps = check_mount_capabilities(self._VOLUME, self._MOUNT, None, {}, run=run)
        assert (caps.attached, caps.unlocked, caps.mounted) == (True, None, False)
        assert caps.cleartext_device is None

    @pytest.mark.parametrize(
        ("source", "matches"),
        [(_DOCS.path, True), ("UUID=1", True), ("/dev/mapper/back--up-b", False)],
    )
    def test_fstab(self, source: str, matches: bool) -> None:  # noqa: FBT001 -- parametrized
        assert fstab_source_matches(source, self._MOUNT, None) is matches


@pytest.mark.parametrize(
    ("container", "unlocked", "device", "mountpoints"),
    [
        (_LOCKED, False, None, ()),
        (_INACTIVE, True, None, ()),
        (_ACTIVE, True, _DOCS.path, ()),
        (_OTHER_MOUNTED, True, _DOCS.path, ("/b",)),
        (_MOUNTED, True, _DOCS.path, ("/mnt/my docs",)),
        (completed(1, stderr="boom"), None, None, ()),
    ],
)
def test_state(
    container: subprocess.CompletedProcess[str],
    unlocked: bool | None,  # noqa: FBT001 -- parametrized
    device: str | None,
    mountpoints: tuple[str, ...],
) -> None:
    run = _host(container=container)
    caps = check_mount_capabilities(_VOLUME, _MOUNT, None, {}, run=run)
    assert caps.unlocked is unlocked
    assert caps.cleartext_device == device
    assert caps.container_mountpoints == mountpoints


@pytest.mark.parametrize(
    ("source", "matches"),
    [
        (_DOCS.path, True),
        ("/dev/back-up/my-docs", True),
        ("UUID=11111111-1111-1111-1111-111111111111", True),
        (f"UUID={_UUID}", False),
        ("/dev/mapper/back--up-other", False),
        (f"/dev/mapper/luks-{_UUID}", False),
    ],
)
def test_fstab_entry_is_known_while_locked(
    source: str,
    matches: bool,  # noqa: FBT001 -- parametrized
) -> None:
    assert fstab_source_matches(source, _MOUNT, None) is matches
