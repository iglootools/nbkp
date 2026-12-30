"""Tests for what a drive that was pulled out left of a disk image without a UUID."""

import base64
import subprocess

import pytest
from jeepney import new_method_return
from jeepney.low_level import Parser
from pydantic import SecretStr

from nbkp.config import (
    Config,
    LocalVolume,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    VolumeSlug,
)
from nbkp.disks.output import mount_failure_detail, umount_failure_detail
from nbkp.disks.session import managed_mount
from nbkp.mountengine.restore import UMOUNT_AND_LOCK, UmountGoal
from nbkp.mountengine.results import MountFailureKind, UmountFailureKind, UmountResult
from nbkp.mountengine.udisks.checks import check_mount_capabilities
from nbkp.mountengine.udisks.detection import find_left_over
from nbkp.mountengine.udisks.device import LoopDevice
from nbkp.mountengine.udisks.left_over import HeldDevice, LeftOver, OpenLoop
from nbkp.mountengine.udisks.lifecycle import mount_volume, umount_volume
from nbkp.mountengine.udisks.veracrypt import build_unlock_call
from tests.fakes import FakeCommandRunner, Response, completed

_IMAGE = "/mnt/usb/docs.img"
_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_LOOP = "/dev/loop3"
_CRYPT = "/dev/mapper/tcrypt-1795"
_LV = "/dev/mapper/back--up-my--docs"

_GONE = completed(0)
_BACK = completed(0, "image\n")
_ATTACHED = completed(0, f"image\nloop {_LOOP}\n")
_HOLDS_VERACRYPT = (
    f"left-over {_LOOP}\n"
    f"holds loop {_LOOP}\n"
    f"holds crypt {_CRYPT}   /run/media/me/my docs\n"
)
_HOLDS_LVM = f"left-over {_LOOP}\nholds loop  {_LOOP}\nholds lvm   {_LV} /mnt/docs\n"
_CLOSE = (
    ("udisksctl", "unmount", "-b", _CRYPT),
    ("udisksctl", "lock", "-b", _LOOP),
    ("udisksctl", "loop-delete", "-b", _LOOP),
)

_VERACRYPT = UdisksMountConfig(
    image=_IMAGE,
    encryption=VeraCryptEncryptionConfig(passphrase_id="docs"),
)


def _lvm(logical_volume: str) -> UdisksMountConfig:
    return UdisksMountConfig(image=_IMAGE, logical_volume=logical_volume)


def _volume(mount: UdisksMountConfig, path: str | None = None) -> LocalVolume:
    return LocalVolume(slug="docs", path=path, mount=mount)


def _host(
    *states: Response,
    lsblk: str = "loop3 loop\ntcrypt-1795 crypt\n",
) -> FakeCommandRunner:
    return (
        FakeCommandRunner()
        .on("sh", returns=list(states))
        .on("lsblk", returns=completed(0, lsblk))
        .on("findmnt", returns=completed(0, f"{_CRYPT} /run/media/me/my docs\n"))
    )


def _umount(
    run: FakeCommandRunner,
    volume: LocalVolume,
    goal: UmountGoal = UMOUNT_AND_LOCK,
) -> UmountResult:
    assert isinstance(volume.mount, UdisksMountConfig)
    return umount_volume(
        volume,
        volume.mount,
        {},
        goal=goal,
        run=run,
        sleep=lambda _: None,
    )


_STEPS = frozenset(
    {"loop-setup", "unmount", "EnableModule", "Deactivate", "lock", "loop-delete"},
)


def _steps(run: FakeCommandRunner) -> list[str]:
    return [
        word
        for cmd in run.commands
        if cmd[0] in {"udisksctl", "busctl"}
        for word in cmd
        if word in _STEPS
    ]


@pytest.mark.parametrize(
    ("path", "goal"),
    [
        # The run that attached it.
        (None, UmountGoal(True, True, True, image_loops=(_LOOP,))),  # noqa: FBT003 -- unmount, lock, detach
        # A later command, which finds it mounted where the config says.
        ("/run/media/me/my docs", UMOUNT_AND_LOCK),
    ],
    ids=["same-run", "declared-path"],
)
def test_a_veracrypt_volume_known_to_be_its_is_closed(
    path: str | None,
    goal: UmountGoal,
) -> None:
    dead = completed(0, _HOLDS_VERACRYPT)
    # Unmounting and locking it take away what told that it was the volume's.
    closed = completed(0, f"left-over {_LOOP}\nholds loop {_LOOP}\n")
    run = _host(dead, closed, _GONE)
    assert _umount(run, _volume(_VERACRYPT, path), goal).success
    assert _steps(run) == ["unmount", "lock", "loop-delete"]


def test_what_udisks_attached_from_the_path_of_the_image_is_closed() -> None:
    known = _HOLDS_VERACRYPT.replace("holds", "same-path\nholds", 1)
    closed = completed(0, f"left-over {_LOOP}\nholds loop {_LOOP}\n")
    run = _host(completed(0, known), closed, _GONE)
    assert _umount(run, _volume(_VERACRYPT)).success
    assert _steps(run) == ["unmount", "lock", "loop-delete"]


def test_what_udisks_attached_from_the_path_is_not_attached_again() -> None:
    known = _HOLDS_VERACRYPT.replace("holds", "same-path\nholds", 1)
    run = _host(completed(0, f"image\n{known}"))
    result = mount_volume(
        _volume(_VERACRYPT),
        _VERACRYPT,
        {},
        lambda _: SecretStr("secret"),
        run=run,
        sleep=lambda _: None,
    )
    assert result.failure_reason is MountFailureKind.IMAGE_LEFT_OPEN
    assert _steps(run) == []


@pytest.mark.parametrize("name", ["back-up/my-docs", "back-up/photos"])
def test_lvm_is_known_by_the_name_of_its_group(name: str) -> None:
    result = mount_volume(
        _volume(_lvm(name)),
        _lvm(name),
        {},
        lambda _: SecretStr("secret"),
        run=_host(completed(0, f"image\n{_HOLDS_LVM}")),
        sleep=lambda _: None,
    )
    assert result.failure_reason is MountFailureKind.IMAGE_LEFT_OPEN
    assert (mount_failure_detail(result) or "").startswith(
        f"the disk image {_IMAGE} is still open on {_LOOP},",
    )


def test_lvm_is_closed() -> None:
    dead = completed(0, _HOLDS_LVM)
    # Once its volume is not active, nothing names the group.
    closed = completed(0, f"left-over {_LOOP}\nholds loop {_LOOP}\n")
    run = _host(dead, closed, _GONE, lsblk="loop3 loop\nback--up-my--docs lvm\n")
    assert _umount(run, _volume(_lvm("back-up/my-docs"))).success
    assert _steps(run) == ["unmount", "EnableModule", "Deactivate", "loop-delete"]


@pytest.mark.parametrize("path", [None, "/mnt/elsewhere"])
def test_what_only_looks_like_it_is_named_and_left_alone(path: str | None) -> None:
    run = _host(completed(0, _HOLDS_VERACRYPT))
    result = _umount(run, _volume(_VERACRYPT, path))
    assert result.failure_reason is UmountFailureKind.IMAGE_LEFT_OPEN
    detail = umount_failure_detail(result) or ""
    assert f"{_LOOP} looks like what is left" in detail
    assert f"udisksctl loop-delete -b {_LOOP}" in detail
    assert _steps(run) == []


@pytest.mark.parametrize("mount", [_lvm("photos/my-docs"), _VERACRYPT])
def test_lvm_of_another_group_is_another_image(mount: UdisksMountConfig) -> None:
    run = _host(completed(0, _HOLDS_LVM))
    assert _umount(run, _volume(mount)).success
    assert _steps(run) == []


def test_the_image_itself_is_closed_whatever_looks_like_it() -> None:
    both = completed(0, f"image\nloop /dev/loop5\n{_HOLDS_VERACRYPT}")
    run = _host(both, both, completed(0, f"image\n{_HOLDS_VERACRYPT}"))
    assert _umount(run, _volume(_VERACRYPT)).success
    assert _steps(run) == ["unmount", "lock", "loop-delete"]


def test_what_looks_like_it_does_not_keep_the_image_from_being_mounted() -> None:
    run = _host(completed(0, f"image\n{_HOLDS_VERACRYPT}"), _ATTACHED).on(
        "udisksctl",
        "loop-setup",
        returns=completed(1, stderr="stop here"),
    )
    result = mount_volume(
        _volume(_VERACRYPT),
        _VERACRYPT,
        {},
        lambda _: SecretStr("secret"),
        run=run,
        sleep=lambda _: None,
    )
    assert result.failure_reason is MountFailureKind.ATTACH_FAILED
    assert _steps(run) == ["loop-setup"]


def test_a_missing_image_says_what_looks_like_it() -> None:
    result = mount_volume(
        _volume(_VERACRYPT),
        _VERACRYPT,
        {},
        lambda _: SecretStr("secret"),
        run=_host(completed(0, _HOLDS_VERACRYPT)),
        sleep=lambda _: None,
    )
    assert result.failure_reason is MountFailureKind.DEVICE_NOT_PRESENT
    assert f"but {_LOOP} looks like what is left" in (
        mount_failure_detail(result) or ""
    )


def test_the_state_of_what_is_left_open_is_shown() -> None:
    volume = _volume(_VERACRYPT, "/run/media/me/my docs")
    run = _host(completed(0, _HOLDS_VERACRYPT)).on("cat", returns=completed(1))
    caps = check_mount_capabilities(volume, _VERACRYPT, None, {}, run=run)
    assert caps.device_present is False
    assert (caps.attached, caps.unlocked, caps.mounted) == (True, True, True)


@pytest.mark.parametrize(
    ("volume", "state", "left"),
    [
        (_volume(_VERACRYPT), "", None),
        (
            _volume(_VERACRYPT),
            _HOLDS_VERACRYPT,
            LeftOver(_LOOP, is_certain=False, closing_commands=_CLOSE),
        ),
        (
            _volume(_lvm("back-up/my-docs")),
            _HOLDS_LVM,
            LeftOver(_LOOP, is_certain=True),
        ),
        # Its UUID is not on that device, so it is another image's.
        (
            _volume(UdisksMountConfig(image=_IMAGE, device_uuid=_UUID)),
            _HOLDS_VERACRYPT,
            None,
        ),
        (_volume(UdisksMountConfig(device_uuid=_UUID)), "", None),
    ],
)
def test_find_left_over(volume: LocalVolume, state: str, left: LeftOver | None) -> None:
    assert isinstance(volume.mount, UdisksMountConfig)
    run = _host(completed(0, state))
    assert find_left_over(volume, volume.mount, {}, run=run) == left


class TestClosingCommands:
    def test_a_cascade_is_locked_once(self) -> None:
        loop = OpenLoop(
            LoopDevice(_LOOP),
            (
                HeldDevice("loop", _LOOP),
                HeldDevice("crypt", f"{_CRYPT}_1"),
                HeldDevice("crypt", _CRYPT, "/run/media/me/my docs"),
            ),
        )
        assert loop.closing_commands == _CLOSE

    def test_the_partitions_in_a_volume_are_closed_before_it(self) -> None:
        loop = OpenLoop(
            LoopDevice(_LOOP),
            (
                HeldDevice("loop", _LOOP),
                HeldDevice("crypt", _CRYPT),
                HeldDevice("loop", "/dev/loop9"),
                HeldDevice("part", "/dev/loop9p1", "/mnt/a"),
            ),
        )
        assert loop.closing_commands == (
            ("udisksctl", "unmount", "-b", "/dev/loop9p1"),
            ("udisksctl", "loop-delete", "-b", "/dev/loop9"),
            *_CLOSE[1:],
        )

    def test_a_device_that_could_not_be_listed_is_detached(self) -> None:
        assert OpenLoop(LoopDevice(_LOOP)).closing_commands == _CLOSE[-1:]


def _unlocked() -> subprocess.CompletedProcess[str]:
    """Return what the script that asks udisks to unlock the volume prints."""
    call = build_unlock_call(_LOOP, SecretStr("secret"), None)
    unlock = Parser().feed(call.partition(b"BEGIN\r\n")[2])[-1]
    path = "/org/freedesktop/UDisks2/block_devices/dm_2d0"
    reply = new_method_return(unlock, "o", (path,)).serialise(serial=9)
    bus = b"DATA\r\nOK 0123456789abcdef0123456789abcdef\r\n"
    return completed(0, base64.encodebytes(bus + reply).decode())


def test_a_run_closes_what_it_attached_itself() -> None:
    """The drive is pulled out while nbkp backs up."""
    volume = _volume(_VERACRYPT)
    run = (
        FakeCommandRunner()
        .on(
            "sh",
            returns=[
                _BACK,
                _ATTACHED,
                _unlocked(),
                completed(0, _HOLDS_VERACRYPT),
                completed(0, f"left-over {_LOOP}\nholds loop {_LOOP}\n"),
                _GONE,
            ],
        )
        .on(
            "lsblk",
            returns=[
                completed(0, "loop3 loop\n"),
                completed(0, "loop3 loop\ntcrypt-1795 crypt\n"),
            ],
        )
        .on("readlink", returns=completed(0, f"{_LOOP}\n"))
        .on(
            "findmnt",
            returns=[
                completed(1),
                completed(0, f"{_CRYPT} /run/media/me/my docs\n"),
            ],
        )
    )
    ends: list[UmountResult] = []
    with managed_mount(
        Config(volumes={VolumeSlug("docs"): volume}),
        {},
        lambda _: SecretStr("secret"),
        on_umount_end=lambda _, result: ends.append(result),
        run=run,
    ) as (mounted, _):
        assert mounted.volumes[VolumeSlug("docs")].path == "/run/media/me/my docs"
    [end] = ends
    assert end.success, umount_failure_detail(end)
    assert _steps(run)[-3:] == ["unmount", "lock", "loop-delete"]
