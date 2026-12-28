"""Tests for how the udisks engine unlocks a VeraCrypt volume, over D-Bus."""

import base64
import subprocess

import pytest
from jeepney import HeaderFields, Message, new_error, new_method_return
from jeepney.low_level import Parser
from pydantic import SecretStr

from nbkp.config import LocalVolume, UdisksMountConfig, VeraCryptEncryptionConfig
from nbkp.mountengine.restore import UMOUNT_AND_LOCK
from nbkp.mountengine.results import MountFailureKind, MountResult
from nbkp.mountengine.udisks.checks import probe_mount_tools
from nbkp.mountengine.udisks.lifecycle import mount_volume, umount_volume
from nbkp.mountengine.udisks.veracrypt import build_unlock_call
from tests import every_host
from tests.fakes import FakeCommandRunner, completed

_IMAGE = "/srv/backup.hc"
_LOOP = "/dev/loop0"
_PARTITION = "f24013df-0001-4000-8000-000000000001"
_LINK = f"/dev/disk/by-partuuid/{_PARTITION}"
_PASSWORD = "correct horse"

_DETACHED = completed(0, "image\n")
_ATTACHED = completed(0, f"image\nloop {_LOOP}\n")
_NOT_MOUNTED = completed(1)
_MOUNTED = completed(0, "/dev/mapper/tcrypt-1792 /run/media/me/vc\n")
_LOCKED = completed(0, "loop0 loop\n")
_UNLOCKED = completed(0, "loop0 loop\ntcrypt-1792_1 crypt\ntcrypt-1792 crypt\n")

# What the bus sends before any message.
_AUTHENTICATED = b"DATA\r\nOK 0123456789abcdef0123456789abcdef\r\n"


def _messages(call: bytes) -> list[Message]:
    _, _, messages = call.partition(b"BEGIN\r\n")
    return list(Parser().feed(messages))


def _reply(message: Message) -> subprocess.CompletedProcess[str]:
    """Return what the script prints once udisks sent *message*."""
    received = _AUTHENTICATED + message.serialise(serial=9)
    return completed(0, base64.encodebytes(received).decode())


def _unlock_call() -> Message:
    _, unlock = _messages(build_unlock_call("/dev/sdb1", SecretStr(_PASSWORD), None))
    return unlock


def _unlocked_as(object_name: str) -> subprocess.CompletedProcess[str]:
    path = f"/org/freedesktop/UDisks2/block_devices/{object_name}"
    return _reply(new_method_return(_unlock_call(), "o", (path,)))


def _refused(message: str) -> subprocess.CompletedProcess[str]:
    name = "org.freedesktop.UDisks2.Error.Failed"
    return _reply(new_error(_unlock_call(), name, "s", (message,)))


def _volume(
    *,
    image: str | None = None,
    partition_uuid: str | None = None,
) -> LocalVolume:
    return LocalVolume(
        slug="vc",
        mount=UdisksMountConfig(
            image=image,
            partition_uuid=partition_uuid,
            encryption=VeraCryptEncryptionConfig(passphrase_id="vc", pim=600),
        ),
    )


_IN_IMAGE = _volume(image=_IMAGE)
_ON_DRIVE = _volume(partition_uuid=_PARTITION.upper())


def _mount(volume: LocalVolume, run: FakeCommandRunner) -> MountResult:
    assert isinstance(volume.mount, UdisksMountConfig)
    return mount_volume(
        volume,
        volume.mount,
        {},
        lambda _: SecretStr(_PASSWORD),
        run=run,
        sleep=lambda _: None,
    )


def _drive(*unlock: subprocess.CompletedProcess[str]) -> FakeCommandRunner:
    """Return a host with the drive plugged in, which answers *unlock* in turn."""
    return (
        FakeCommandRunner()
        .on("readlink", returns=completed(0, "/dev/sdb1\n"))
        .on("sh", returns=list(unlock))
        .on("lsblk", returns=_LOCKED)
        .on("findmnt", returns=[_NOT_MOUNTED, _MOUNTED])
    )


class TestUnlockCall:
    def test_asks_udisks_to_unlock_the_device(self) -> None:
        hello, unlock = _messages(
            build_unlock_call("/dev/dm-0", SecretStr(_PASSWORD), 600),
        )
        assert hello.header.fields[HeaderFields.member] == "Hello"
        assert unlock.header.fields[HeaderFields.path] == (
            "/org/freedesktop/UDisks2/block_devices/dm_2d0"
        )
        assert unlock.body == (
            _PASSWORD,
            {"auth.no_user_interaction": ("b", True), "pim": ("u", 600)},
        )

    def test_leaves_the_pim_out_without_one(self) -> None:
        assert "pim" not in _unlock_call().body[1]


class TestMount:
    def test_a_partition(self) -> None:
        run = _drive(_unlocked_as("dm_2d4"))
        result = _mount(_ON_DRIVE, run)
        assert result.success
        assert result.cleartext_device == "/dev/dm-4"
        assert result.effective_path == "/run/media/me/vc"
        assert ["readlink", "-f", _LINK] in run.commands

    def test_the_password_only_goes_to_stdin(self) -> None:
        run = _drive(_unlocked_as("dm_2d4"))
        _mount(_ON_DRIVE, run)
        encoded = base64.b64encode(_PASSWORD.encode()).decode().rstrip("=")
        words = [word for cmd in run.commands for word in cmd]
        assert not any(_PASSWORD in word or encoded in word for word in words)
        [stdin] = [call.stdin for call in run.calls if call.stdin is not None]
        assert _PASSWORD.encode() in base64.b64decode(stdin)

    def test_an_image_is_attached_then_unlocked(self) -> None:
        run = (
            FakeCommandRunner()
            .on("readlink", returns=completed(0, f"{_LOOP}\n"))
            .on("sh", returns=[_DETACHED, _ATTACHED, _unlocked_as("dm_2d4")])
            .on("lsblk", returns=_LOCKED)
            .on("findmnt", returns=[_NOT_MOUNTED, _MOUNTED])
        )
        result = _mount(_IN_IMAGE, run)
        assert result.success
        assert result.attached is True
        assert [cmd[1] for cmd in run.commands_starting_with("udisksctl")] == [
            "loop-setup",
            "mount",
        ]

    def test_a_refused_password_is_reported_at_once(self) -> None:
        run = _drive(_refused("Error unlocking /dev/sdb1: Operation not permitted"))
        result = _mount(_ON_DRIVE, run)
        assert result.failure_reason is MountFailureKind.UNLOCK_FAILED
        assert result.failure is not None
        assert "Operation not permitted" in (result.failure.message or "")
        assert len(run.commands_starting_with("sh")) == 1

    def test_waits_for_udisks_to_know_the_device(self) -> None:
        run = _drive(
            _refused("Object does not exist at path “/org/…/sdb1”"),
            _unlocked_as("dm_2d4"),
        )
        assert _mount(_ON_DRIVE, run).success

    def test_a_refusal_of_polkit_is_not_a_wrong_password(self) -> None:
        run = _drive(_refused("Not authorized to perform operation"))
        result = _mount(_ON_DRIVE, run)
        assert result.failure_reason is MountFailureKind.NOT_AUTHORIZED

    @pytest.mark.parametrize(
        ("answer", "message"),
        [
            (completed(127, stderr="systemd-stdio-bridge: not found"), "not found"),
            (completed(0), "no reply from udisks"),
            (completed(0, "not base64"), "no reply from udisks"),
        ],
    )
    def test_no_reply_is_a_failure(
        self,
        answer: subprocess.CompletedProcess[str],
        message: str,
    ) -> None:
        result = _mount(_ON_DRIVE, _drive(answer))
        assert result.failure_reason is MountFailureKind.UNLOCK_FAILED
        assert result.failure is not None
        assert message in (result.failure.message or "")

    def test_an_unplugged_drive_is_not_unlocked(self) -> None:
        run = FakeCommandRunner().on("test", returns=completed(1))
        result = _mount(_ON_DRIVE, run)
        assert result.failure_reason is MountFailureKind.DEVICE_NOT_PRESENT
        assert result.failure is not None
        assert result.failure.partition_uuid == _PARTITION.upper()


def test_unmounts_locks_and_detaches_the_image() -> None:
    run = (
        FakeCommandRunner()
        .on("sh", returns=[_ATTACHED, _ATTACHED, _DETACHED])
        .on("lsblk", returns=_UNLOCKED)
        .on("findmnt", returns=_MOUNTED)
    )
    assert isinstance(_IN_IMAGE.mount, UdisksMountConfig)
    result = umount_volume(
        _IN_IMAGE,
        _IN_IMAGE.mount,
        {},
        goal=UMOUNT_AND_LOCK,
        run=run,
        sleep=lambda _: None,
    )
    assert result.success
    assert [cmd[1:4] for cmd in run.commands_starting_with("udisksctl")] == [
        ["unmount", "-b", "/dev/mapper/tcrypt-1792"],
        ["lock", "-b", _LOOP],
        ["loop-delete", "-b", _LOOP],
    ]


def test_preflight_looks_for_every_program_it_runs() -> None:
    run = _drive(_unlocked_as("dm_2d4"))
    assert _mount(_ON_DRIVE, run).success
    looked_for: set[str] = set()

    def which(program: str) -> str:
        looked_for.add(program)
        return f"/usr/bin/{program}"

    probe_mount_tools(_ON_DRIVE, {}, run=FakeCommandRunner(), which=which)
    assert {cmd[0] for cmd in run.commands} - every_host.PROGRAMS <= looked_for
    assert "systemd-stdio-bridge" in looked_for
