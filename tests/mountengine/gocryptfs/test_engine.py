"""Tests for the engine that opens the folders gocryptfs encrypts."""

import json
import subprocess

import pytest
from pydantic import SecretStr

from nbkp.config import GocryptfsMountConfig, LocalVolume
from nbkp.credentials import CredentialError, CredentialErrorKind
from nbkp.mountengine.capabilities import MountCapabilities, MountToolCapabilities
from nbkp.mountengine.comparison import DriveField
from nbkp.mountengine.folders import FolderEngine
from nbkp.mountengine.gocryptfs.engine import GocryptfsFolder
from nbkp.mountengine.restore import FoundState, UmountGoal
from nbkp.mountengine.results import (
    LifecycleStep,
    MountFailureKind,
    MountResult,
    UmountFailureKind,
    UmountResult,
)
from tests.fakes import FakeCommandRunner, completed

_FOLDER = "/srv/my docs, encrypted"
_PATH = "/mnt/docs"
_OPEN = ["gocryptfs", "-q", "--", _FOLDER, _PATH]
_MOUNT = GocryptfsMountConfig(encrypted_dir=_FOLDER, passphrase_id="docs")
_VOLUME = LocalVolume(slug="docs", path=_PATH, mount=_MOUNT)
_UNMOUNT = UmountGoal(unmount=True, lock=True, detach=False)

# What findmnt of util-linux 2.41 prints for a folder open at /mnt/docs. gocryptfs
# replaces the comma, which would end its name there.
_SOURCE = "/srv/my docs_ encrypted"
_NONE_OPEN = completed(1)
_PASSPHRASE = SecretStr("it's secret")


def _mounted(*places: tuple[str, str]) -> subprocess.CompletedProcess[str]:
    mounts = [{"source": source, "target": target} for source, target in places]
    return completed(stdout=json.dumps({"filesystems": mounts}))


def _host(*mounts: subprocess.CompletedProcess[str]) -> FakeCommandRunner:
    """Return a host whose folder is there, with *mounts* one read after the other."""
    return (
        FakeCommandRunner()
        .on("readlink", returns=completed(1))
        .on("findmnt", returns=list(mounts) or [_NONE_OPEN])
    )


def _engine() -> FolderEngine:
    return FolderEngine(
        lambda volume: GocryptfsFolder(_MOUNT, volume.path or ""),
        sleep=lambda _: None,
    )


def _mount(
    run: FakeCommandRunner,
    passphrase: SecretStr | CredentialError = _PASSPHRASE,
) -> tuple[MountResult, list[FoundState]]:
    def answer(_: str) -> SecretStr:
        if isinstance(passphrase, CredentialError):
            raise passphrase
        return passphrase

    found = list[FoundState]()
    result = _engine().mount(_VOLUME, {}, answer, on_found=found.append, run=run)
    return result, found


def _umount(run: FakeCommandRunner, goal: UmountGoal = _UNMOUNT) -> UmountResult:
    return _engine().umount(_VOLUME, {}, goal=goal, run=run)


def _check(run: FakeCommandRunner) -> MountCapabilities:
    return _engine().check(_VOLUME, {}, tools=None, observation=None, run=run)


class TestMount:
    def test_opens_the_folder_at_the_path(self) -> None:
        run = _host()

        result, found = _mount(run)

        assert result.success, result
        assert result.effective_path == _PATH
        assert found == [FoundState(unlocked=False, mounted=False)]
        assert run.commands[-1] == _OPEN

    def test_shows_the_passphrase_to_nobody(self) -> None:
        run = _host()

        _mount(run)

        assert run.calls[-1].stdin == "it's secret"
        assert not any("secret" in arg for cmd in run.commands for arg in cmd)

    def test_leaves_an_open_one_alone(self) -> None:
        run = _host(_mounted(("/srv/other", "/mnt/other"), (_SOURCE, _PATH)))

        result, found = _mount(run)

        assert result.success
        assert found == [FoundState(unlocked=True, mounted=True)]
        assert _OPEN not in run.commands

    def test_one_that_is_open_at_another_path_is_not_used(self) -> None:
        run = _host(_mounted((_SOURCE, "/mnt/elsewhere")))

        result, _ = _mount(run)

        assert result.failure_reason is MountFailureKind.MOUNTED_ELSEWHERE
        assert result.failure is not None
        assert result.failure.mounted_at == "/mnt/elsewhere"
        assert _OPEN not in run.commands

    def test_one_that_is_open_twice_is_used_where_it_should_be(self) -> None:
        run = _host(_mounted((_SOURCE, "/mnt/elsewhere"), (_SOURCE, _PATH)))

        assert _mount(run)[0].success

    def test_finds_an_open_one_through_a_link(self) -> None:
        run = (
            FakeCommandRunner()
            .on("readlink", "-f", "--", _PATH, returns=completed(stdout="/data/docs\n"))
            .on("readlink", returns=completed(1))
            .on("findmnt", returns=_mounted((_SOURCE, "/data/docs")))
        )

        result, _ = _mount(run)

        assert result.success
        assert result.effective_path == _PATH

    def test_a_folder_that_is_not_there(self) -> None:
        run = _host().on("test", returns=completed(1))

        result, found = _mount(run)

        assert result.failure_reason is MountFailureKind.DEVICE_NOT_PRESENT
        assert result.failure is not None
        assert result.failure.folder == _FOLDER
        assert found == []

    def test_a_folder_that_cannot_be_looked_for(self) -> None:
        run = (
            _host()
            .on("test", returns=completed(1))
            .on("sh", returns=completed(1, stderr="/srv\n"))
        )

        result, _ = _mount(run)

        assert result.failure_reason is MountFailureKind.IMAGE_UNREADABLE
        assert result.failure is not None
        assert result.failure.directory == "/srv"

    @pytest.mark.parametrize(
        ("exit_code", "reason", "step"),
        [
            (12, MountFailureKind.UNLOCK_FAILED, LifecycleStep.UNLOCK),
            (10, MountFailureKind.MOUNT_FAILED, LifecycleStep.MOUNT),
            (127, MountFailureKind.TOOL_NOT_AVAILABLE, LifecycleStep.MOUNT),
        ],
        ids=["wrong passphrase", "path not empty", "not installed"],
    )
    def test_says_why_it_does_not_open(
        self,
        exit_code: int,
        reason: MountFailureKind,
        step: LifecycleStep,
    ) -> None:
        run = _host().on("gocryptfs", returns=completed(exit_code, stderr="it says\n"))

        result, _ = _mount(run)

        assert result.failure_reason is reason
        assert result.failure is not None
        assert (result.failure.step, result.failure.message) == (step, "it says")
        assert (result.unlocked, result.mounted) == (False, False)
        assert run.commands.count(_OPEN) == 1

    def test_no_passphrase(self) -> None:
        result, _ = _mount(_host(), CredentialError(CredentialErrorKind.NOT_FOUND))

        assert result.failure_reason is MountFailureKind.PASSPHRASE_NOT_AVAILABLE

    @pytest.mark.parametrize("answered", [False, True])
    def test_a_host_that_does_not_answer(self, *, answered: bool) -> None:
        run = FakeCommandRunner()
        first = [completed()] if answered else []
        run.on("test", returns=[*first, OSError("no route")])
        run.on("readlink", returns=OSError("no route"))

        result, _ = _mount(run)

        assert result.failure_reason is MountFailureKind.UNREACHABLE
        assert result.host_answered is answered

    def test_mounts_that_cannot_be_read(self) -> None:
        result, _ = _mount(_host(completed(1, stdout="not json", stderr="broken")))

        assert result.failure_reason is MountFailureKind.PROBE_FAILED


class TestUmount:
    def test_closes_it_where_it_is_open(self) -> None:
        run = _host(_mounted((_SOURCE, "/mnt/elsewhere")))

        assert _umount(run).success
        assert run.commands[-1][-1] == "/mnt/elsewhere"
        assert "fusermount3" in run.commands[-1][2]

    def test_closes_one_whose_drive_was_pulled_out(self) -> None:
        run = _host(_mounted((_SOURCE, _PATH))).on("test", returns=completed(1))

        assert _umount(run).success
        assert run.commands[-1][-1] == _PATH

    @pytest.mark.parametrize(
        ("mounts", "goal"),
        [
            (_NONE_OPEN, _UNMOUNT),
            (
                _mounted((_SOURCE, _PATH)),
                UmountGoal(unmount=False, lock=False, detach=False),
            ),
        ],
        ids=["closed already", "kept"],
    )
    def test_closes_nothing(
        self,
        mounts: subprocess.CompletedProcess[str],
        goal: UmountGoal,
    ) -> None:
        run = _host(mounts)

        assert _umount(run, goal).success
        assert run.commands_starting_with("sh") == []

    @pytest.mark.parametrize(
        ("message", "attempts"),
        [("Device or resource busy", 5), ("not permitted", 1)],
    )
    def test_only_a_busy_one_is_tried_again(self, message: str, attempts: int) -> None:
        run = _host(_mounted((_SOURCE, _PATH)))
        run.on("sh", returns=completed(1, stderr=message))

        result = _umount(run)

        assert result.failure_reason is UmountFailureKind.UNMOUNT_FAILED
        assert len(run.commands_starting_with("sh")) == attempts

    @pytest.mark.parametrize(
        ("answer", "reason"),
        [
            (completed(127), UmountFailureKind.TOOL_NOT_AVAILABLE),
            (completed(1, stdout="not json"), UmountFailureKind.PROBE_FAILED),
            (OSError("no route"), UmountFailureKind.UNREACHABLE),
        ],
    )
    def test_says_why_it_cannot_look(
        self,
        answer: subprocess.CompletedProcess[str] | OSError,
        reason: UmountFailureKind,
    ) -> None:
        run = FakeCommandRunner().on("findmnt", returns=answer)

        assert _umount(run).failure_reason is reason


class TestCheck:
    @pytest.mark.parametrize(
        ("mounts", "state"),
        [
            (_NONE_OPEN, (True, False, None)),
            (_mounted((_SOURCE, _PATH)), (True, True, None)),
            (
                _mounted((_SOURCE, "/mnt/elsewhere")),
                (True, True, MountFailureKind.MOUNTED_ELSEWHERE),
            ),
            (completed(1, stdout="not json"), (None, None, None)),
        ],
    )
    def test_reads_the_state(
        self,
        mounts: subprocess.CompletedProcess[str],
        state: tuple[bool | None, bool | None, MountFailureKind | None],
    ) -> None:
        caps = _check(_host(mounts))

        assert caps.unlocked is caps.mounted
        assert (
            caps.device_present,
            caps.mounted,
            caps.mount_failure_reason,
        ) == state

    def test_a_folder_that_cannot_be_looked_for_is_not_absent(self) -> None:
        run = _host().on("test", returns=completed(1)).on("sh", returns=completed(1))

        caps = _check(run)

        assert caps.device_present is None
        assert caps.mount_failure_reason is MountFailureKind.IMAGE_UNREADABLE

    def test_a_host_without_the_tool_is_asked_nothing(self) -> None:
        run = _host()

        caps = _engine().check(
            _VOLUME,
            {},
            tools=MountToolCapabilities(has_gocryptfs=False),
            observation=None,
            run=run,
        )

        assert caps.device_present is None
        assert run.commands == []

    def test_compares_only_that_it_is_there(self) -> None:
        there = _engine().compare(_VOLUME, {}, run=_host())
        assert there is not None
        assert [check.field for check in there] == [
            DriveField.FOLDER,
            DriveField.ENCRYPTION,
        ]
        gone = _host().on("test", returns=completed(1))
        assert _engine().compare(_VOLUME, {}, run=gone) is None
