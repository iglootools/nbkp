"""Tests for the engine that unlocks the folders fscrypt encrypts."""

import subprocess

import pytest
from pydantic import SecretStr

from nbkp.config import FscryptMountConfig, LocalVolume
from nbkp.mountengine.capabilities import MountCapabilities, MountToolCapabilities
from nbkp.mountengine.folders import FolderEngine
from nbkp.mountengine.fscrypt.engine import FscryptFolder
from nbkp.mountengine.restore import FoundState, UmountGoal
from nbkp.mountengine.results import (
    MountFailureKind,
    MountResult,
    UmountFailureKind,
    UmountResult,
)
from tests.fakes import FakeCommandRunner, completed

_PATH = "/srv/my docs"
_UNLOCK = ["fscrypt", "unlock", "--quiet", _PATH]
_LOCK = ["fscrypt", "lock", "--quiet", _PATH]
_MOUNT = FscryptMountConfig(passphrase_id="docs")
_VOLUME = LocalVolume(slug="docs", path=_PATH, mount=_MOUNT)


def _status(unlocked: str) -> subprocess.CompletedProcess[str]:
    """Return what fscrypt 0.3.5 prints about a folder."""
    return completed(
        stdout=(
            f'"{_PATH}" is encrypted with fscrypt.\n\n'
            "Policy:   6adca7f4f2ce2a7ce8d5d4b7a1b0ab05\n"
            "Options:  padding:32  contents:AES_256_XTS  policy_version:2\n"
            f"Unlocked: {unlocked}\n\n"
            "Protected with 1 protector:\n"
        ),
    )


_LOCKED, _OPEN = _status("No"), _status("Yes")
_HALF = _status("Partially (incompletely locked)")
_ORDINARY = completed(
    1,
    stderr=f'[ERROR] fscrypt status: file or directory "{_PATH}" is not\nencrypted\n',
)
_NOT_SET_UP = completed(1, stderr='"/etc/fscrypt.conf" doesn\'t exist')
# It wraps its messages.
_BUSY = completed(
    1,
    stderr=(
        "[ERROR] fscrypt lock: Directory was incompletely locked because some files are"
        " still\nopen. These files remain accessible.\n"
    ),
)


def _host(status: subprocess.CompletedProcess[str]) -> FakeCommandRunner:
    return FakeCommandRunner().on("fscrypt", "status", returns=status)


def _engine() -> FolderEngine:
    return FolderEngine(
        lambda volume: FscryptFolder(_MOUNT, volume.path or ""),
        sleep=lambda _: None,
    )


def _mount(run: FakeCommandRunner) -> tuple[MountResult, list[FoundState]]:
    found = list[FoundState]()
    result = _engine().mount(
        _VOLUME,
        {},
        lambda _: SecretStr("it's secret"),
        on_found=found.append,
        run=run,
    )
    return result, found


def _umount(run: FakeCommandRunner) -> UmountResult:
    goal = UmountGoal(unmount=True, lock=True, detach=False)
    return _engine().umount(_VOLUME, {}, goal=goal, run=run)


def _check(run: FakeCommandRunner) -> MountCapabilities:
    return _engine().check(_VOLUME, {}, tools=None, observation=None, run=run)


def test_unlocks_the_folder_where_it_is() -> None:
    run = _host(_LOCKED)

    result, found = _mount(run)

    assert result.success, result
    assert result.effective_path == _PATH
    assert found == [FoundState(unlocked=False, mounted=False)]
    assert run.commands[-1] == _UNLOCK
    assert run.calls[-1].stdin == "it's secret"


def test_leaves_an_unlocked_one_alone() -> None:
    run = _host(_OPEN)

    result, found = _mount(run)

    assert result.success
    assert found == [FoundState(unlocked=True, mounted=True)]
    assert _UNLOCK not in run.commands


def test_unlocks_one_that_was_locked_in_part() -> None:
    run = _host(_HALF)

    assert _mount(run)[0].success
    assert run.commands[-1] == _UNLOCK


def test_a_folder_that_is_not_encrypted_is_never_written_to() -> None:
    result, _ = _mount(_host(_ORDINARY))

    assert result.failure_reason is MountFailureKind.DEVICE_NOT_PRESENT


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (
            completed(1, stderr="[ERROR] fscrypt unlock: incorrect key provided"),
            MountFailureKind.UNLOCK_FAILED,
        ),
        (completed(1, stderr="something else"), MountFailureKind.MOUNT_FAILED),
        (completed(127), MountFailureKind.TOOL_NOT_AVAILABLE),
    ],
    ids=["wrong passphrase", "another error", "not installed"],
)
def test_says_why_it_does_not_unlock(
    answer: subprocess.CompletedProcess[str],
    reason: MountFailureKind,
) -> None:
    run = _host(_LOCKED).on("fscrypt", "unlock", returns=answer)

    assert _mount(run)[0].failure_reason is reason


def test_a_state_that_cannot_be_read() -> None:
    assert _mount(_host(_NOT_SET_UP))[0].failure_reason is MountFailureKind.PROBE_FAILED
    assert _umount(_host(completed(stdout="?"))).failure_reason is (
        UmountFailureKind.PROBE_FAILED
    )


@pytest.mark.parametrize("status", [_OPEN, _HALF], ids=["unlocked", "locked in part"])
def test_locks_it(status: subprocess.CompletedProcess[str]) -> None:
    run = _host(status)

    assert _umount(run).success
    assert run.commands[-1] == _LOCK


def test_locks_nothing_that_is_locked() -> None:
    run = _host(_LOCKED)

    assert _umount(run).success
    assert _LOCK not in run.commands


@pytest.mark.parametrize(
    ("answer", "attempts"),
    [(_BUSY, 5), (completed(1, stderr="not permitted"), 1)],
)
def test_only_a_busy_one_is_tried_again(
    answer: subprocess.CompletedProcess[str],
    attempts: int,
) -> None:
    run = _host(_OPEN).on("fscrypt", "lock", returns=answer)

    assert _umount(run).failure_reason is UmountFailureKind.UNMOUNT_FAILED
    assert run.commands.count(_LOCK) == attempts


@pytest.mark.parametrize(
    ("status", "state"),
    [
        (_LOCKED, (True, False, False)),
        (_OPEN, (True, True, True)),
        (_HALF, (True, True, False)),
        (_ORDINARY, (False, False, False)),
        (_NOT_SET_UP, (None, None, None)),
    ],
    ids=["locked", "unlocked", "locked in part", "not encrypted", "not set up"],
)
def test_reads_the_state(
    status: subprocess.CompletedProcess[str],
    state: tuple[bool | None, bool | None, bool | None],
) -> None:
    caps = _check(_host(status))

    assert (caps.device_present, caps.unlocked, caps.mounted) == state


def test_a_host_where_it_is_not_set_up_is_asked_nothing() -> None:
    run = _host(_LOCKED)

    caps = _engine().check(
        _VOLUME,
        {},
        tools=MountToolCapabilities(has_fscrypt=True, fscrypt_set_up=False),
        observation=None,
        run=run,
    )

    assert caps.device_present is None
    assert run.commands == []
