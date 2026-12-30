"""Tests for how the udisks engine opens and closes the partitions inside a volume."""

import base64
import os
import tempfile

import pytest
from jeepney import FileDescriptor, Message, MessageType, new_error, new_method_return
from jeepney.low_level import Parser
from pydantic import SecretStr

from nbkp.config import LocalVolume, LuksEncryptionConfig, UdisksMountConfig
from nbkp.mountengine.restore import FoundState, KeepReason, UmountGoal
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
from nbkp.mountengine.udisks.lifecycle import mount_volume, umount_volume
from nbkp.mountengine.udisks.partitions import build_attach_calls
from tests.fakes import FakeCommandRunner, Response, completed

_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_INNER = "44444444-5555-6666-7777-888888888888"
_PATH = f"/dev/disk/by-uuid/{_INNER}"
_MOUNT = UdisksMountConfig(
    device_uuid=_UUID,
    encryption=LuksEncryptionConfig(passphrase_id="docs"),
    volume_uuid=_INNER,
)
_VOLUME = LocalVolume(slug="docs", mount=_MOUNT)

_LOCKED = completed(0, "sdb1 part\n")
_UNLOCKED = completed(0, "sdb1 part\nluks-x crypt\n")
_DETACHED = completed(0, "image\n")
_LOOP = "image\nloop /dev/loop0\n"
_ATTACHED = completed(0, f"uuid /dev/loop0p1\n{_LOOP}")
_OTHER_MOUNTED = completed(0, f"uuid /dev/loop0p1\n{_LOOP}holds part /dev/loop0p1 /b\n")
_WITHOUT_IT = completed(0, _LOOP)


def _reply(message: Message) -> Response:
    encoded = base64.b64encode(message.serialise(serial=9)).decode()
    return completed(0, f"{encoded}\n")


def _call() -> Message:
    parser = Parser()
    parser.add_data(build_attach_calls("/dev/dm-0", 512)[1])
    call = parser.get_next_message()
    assert isinstance(call, Message)
    return call


_DONE = _reply(new_method_return(_call(), "o", ("/loop0",)))


def _refusal(name: str, text: str) -> Response:
    return _reply(new_error(_call(), f"org.freedesktop.{name}", "s", (text,)))


def _host(
    *,
    container: Response | list[Response] = _UNLOCKED,
    inside: Response | list[Response] = _ATTACHED,
    attach: Response | list[Response] = _DONE,
    sector_size: int = 512,
) -> FakeCommandRunner:
    """Return a host, with the states its container and what is in it go through."""
    return (
        FakeCommandRunner()
        .on("lsblk", "-dnro", returns=completed(0, f"{sector_size}\n"))
        .on("lsblk", returns=container)
        .on("readlink", returns=completed(0, "/dev/dm-0\n"))
        .on("findmnt", returns=completed(1))
        .on("sh", returns=inside)
        .on("python3", returns=attach)
        .on("udisksctl", "unlock", returns=completed(0, "Unlocked."))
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


def _umount(run: FakeCommandRunner, goal: UmountGoal | None = None) -> UmountResult:
    return umount_volume(
        _VOLUME,
        _MOUNT,
        {},
        goal=goal or UmountGoal(unmount=True, lock=True, detach=True),
        run=run,
        sleep=lambda _: None,
    )


def _actions(run: FakeCommandRunner) -> list[str]:
    """Return what udisks was asked to do, in order."""
    names = {"udisksctl": 1, "busctl": 7, "python3": 0}
    return [cmd[names[cmd[0]]] for cmd in run.commands if cmd[0] in names]


def test_the_calls_open_the_device_then_attach_the_file_received() -> None:
    with tempfile.TemporaryFile() as opened:
        received = FileDescriptor(os.dup(opened.fileno()))
        parser = Parser()
        parser.add_data(b"".join(build_attach_calls("/dev/dm-0", 4096)), [received])
        messages = [parser.get_next_message() for _ in range(3)]
        received.close()
    hello, open_device, attach = (m for m in messages if m is not None)
    assert hello.header.message_type is MessageType.method_call
    assert open_device.body == ("rw", {"auth.no_user_interaction": ("b", True)})
    assert attach.body == (
        received,
        {"auth.no_user_interaction": ("b", True), "sector-size": ("t", 4096)},
    )
    paths = [str(m.header.fields) for m in (open_device, attach)]
    assert "/org/freedesktop/UDisks2/block_devices/dm_2d0" in paths[0]
    assert "/org/freedesktop/UDisks2/Manager" in paths[1]


class TestMount:
    def test_unlocks_attaches_then_mounts_the_partition(self) -> None:
        run = _host(container=[_LOCKED, _UNLOCKED], inside=[_DETACHED, _ATTACHED])
        found: list[FoundState] = []

        result = _mount(run, found)

        assert result.success
        assert (result.unlocked, result.cleartext_device) == (True, _PATH)
        assert _actions(run) == ["unlock", "python3", "mount"]
        assert found[0] == FoundState(unlocked=False, mounted=False)
        [mount] = run.commands_starting_with("udisksctl", "mount")
        assert mount[3] == _PATH

    def test_one_already_attached_is_not_attached_again(self) -> None:
        run = _host()
        assert _mount(run).success
        assert _actions(run) == ["mount"]

    @pytest.mark.parametrize("before", [_DETACHED, _WITHOUT_IT])
    def test_large_sectors_are_read_again(self, before: Response) -> None:
        """Also when an earlier run was interrupted right after attaching."""
        run = _host(inside=[before, _WITHOUT_IT, _ATTACHED], sector_size=4096)
        assert _mount(run).success
        assert _actions(run)[-2:] == ["Rescan", "mount"]
        [rescan] = run.commands_starting_with("busctl")
        assert "/org/freedesktop/UDisks2/block_devices/loop0" in rescan

    @pytest.mark.parametrize(
        ("inside", "other"),
        [
            ([_DETACHED, _WITHOUT_IT], None),
            (completed(0, f"uuid /dev/sdc1\n{_LOOP}"), "/dev/sdc1"),
        ],
    )
    def test_a_uuid_that_is_not_in_it(
        self,
        inside: Response | list[Response],
        other: str | None,
    ) -> None:
        run = _host(inside=inside)
        result = _mount(run)
        assert result.failure_reason is MountFailureKind.PARTITION_NOT_FOUND
        assert result.unlocked is True
        assert result.failure == LifecycleFailure(
            volume_uuid=_INNER,
            other_device=other,
        )
        assert "mount" not in _actions(run)

    @pytest.mark.parametrize(
        ("attach", "reason"),
        [
            (
                _refusal("UDisks2.Error.NotAuthorized", "Not authorized to perform"),
                MountFailureKind.NOT_AUTHORIZED,
            ),
            (completed(1, stderr="no such socket"), MountFailureKind.MOUNT_FAILED),
            (completed(0, "?"), MountFailureKind.MOUNT_FAILED),
            (completed(0, ""), MountFailureKind.MOUNT_FAILED),
        ],
    )
    def test_a_failure_to_attach(
        self,
        attach: Response,
        reason: MountFailureKind,
    ) -> None:
        result = _mount(_host(inside=_DETACHED, attach=attach))
        assert result.failure_reason is reason
        assert result.failure is not None
        assert result.failure.step is LifecycleStep.ATTACH

    def test_a_host_without_python(self) -> None:
        missing = completed(127, stderr="python3: command not found")
        result = _mount(_host(inside=_DETACHED, attach=missing))
        assert result.failure_reason is MountFailureKind.TOOL_NOT_AVAILABLE
        assert result.failure is not None
        assert result.failure.tool == "python3"


class TestUmount:
    def test_detaches_before_locking(self) -> None:
        run = _host(inside=[_ATTACHED, _ATTACHED, _DETACHED])
        assert _umount(run).kept is None
        assert _actions(run) == ["loop-delete", "lock"]

    def test_stays_unlocked_while_another_partition_is_mounted(self) -> None:
        run = _host(inside=_OTHER_MOUNTED)
        assert _umount(run).kept is KeepReason.CONTAINER_IN_USE
        assert _actions(run) == []

    def test_a_container_found_unlocked_stays_so(self) -> None:
        run = _host()
        assert _umount(run, UmountGoal(unmount=True, lock=False, detach=False)).success
        assert _actions(run) == []

    def test_is_locked_when_nothing_was_attached(self) -> None:
        run = _host(inside=_DETACHED)
        assert _umount(run).success
        assert _actions(run) == ["lock"]

    def test_a_locked_container_needs_nothing(self) -> None:
        run = _host(container=_LOCKED)
        assert _umount(run).success
        assert _actions(run) == []

    def test_one_that_stays_attached_is_not_locked(self) -> None:
        run = _host(inside=_ATTACHED)
        assert _umount(run).failure_reason is UmountFailureKind.DETACH_FAILED
        assert "lock" not in _actions(run)


@pytest.mark.parametrize(
    ("container", "inside", "unlocked", "device", "mountpoints"),
    [
        (_LOCKED, _DETACHED, False, None, ()),
        (_UNLOCKED, _DETACHED, True, None, ()),
        (_UNLOCKED, _ATTACHED, True, _PATH, ()),
        (_UNLOCKED, _OTHER_MOUNTED, True, _PATH, ("/b",)),
    ],
)
def test_state(
    container: Response,
    inside: Response,
    unlocked: bool | None,  # noqa: FBT001 -- parametrized
    device: str | None,
    mountpoints: tuple[str, ...],
) -> None:
    run = _host(container=container, inside=inside)
    caps = check_mount_capabilities(_VOLUME, _MOUNT, None, {}, run=run)
    assert caps.unlocked is unlocked
    assert caps.cleartext_device == device
    assert caps.container_mountpoints == mountpoints


@pytest.mark.parametrize(
    ("source", "matches"),
    [
        (_PATH, True),
        (f"UUID={_INNER}", True),
        (f"UUID={_UUID}", False),
        (f"/dev/mapper/luks-{_UUID}", False),
    ],
)
def test_fstab_entry_is_known_while_locked(
    source: str,
    matches: bool,  # noqa: FBT001 -- parametrized
) -> None:
    assert fstab_source_matches(source, _MOUNT, None) is matches
