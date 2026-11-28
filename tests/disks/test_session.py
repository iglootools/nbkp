"""
Tests for nbkp.disks.session (managed_session: lock, passphrases, mount, umount).

The volume ``enc`` is a LUKS drive found unlocked and mounted; on exit the umount
succeeds and the lock answers what each test scripts.
"""

from collections.abc import Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import override

import pytest

from nbkp.config import Config, CredentialProvider, LocalVolume
from nbkp.credentials import PassphrasePrefetch
from nbkp.disks import (
    MountObservation,
    MountObserver,
    MountResult,
    UmountResult,
    managed_session,
)
from nbkp.runlock import RunLockError, RunLockErrorKind
from tests.fakes import BodyError, FakeRunLock, completed, fake_runtime
from tests.fixtures.disks import BUSY, LOCK_FAILED, encrypted_volume, mounted_drive_host

_CONFIG = Config(
    volumes={"enc": encrypted_volume()},
    credential_provider=CredentialProvider.ENV,
)
_ENVIRON = {"NBKP_PASSPHRASE_ENC": "secret"}


class _Recorder(MountObserver):
    def __init__(self) -> None:
        self.events: list[str] = []

    @override
    def on_prefetch_start(self, passphrase_id: str) -> None:
        self.events.append(f"prefetch-start {passphrase_id}")

    @override
    def on_prefetch_end(self, passphrase_id: str, result: PassphrasePrefetch) -> None:
        self.events.append(f"prefetch-end {passphrase_id} {result.success}")

    @override
    def on_mount_start(self, slug: str) -> None:
        self.events.append(f"mount-start {slug}")

    @override
    def on_mount_end(self, slug: str, result: MountResult) -> None:
        self.events.append(f"mount-end {slug} {result.success}")

    @override
    def on_mounted(
        self,
        config: Config,
        observations: Mapping[str, MountObservation],
    ) -> None:
        self.events.append(f"mounted {','.join(observations)}")

    @override
    def on_umount_start(self, slug: str) -> None:
        self.events.append(f"umount-start {slug}")

    @override
    def on_umount_end(self, slug: str, result: UmountResult) -> None:
        self.events.append(f"umount-end {slug} {result.success}")


def _held_lock(path: Path) -> AbstractContextManager[None]:
    """Refuse the run lock, as when another command holds it."""
    raise RunLockError(RunLockErrorKind.RUN_IN_PROGRESS, path)


class TestPhases:
    def test_runs_the_phases_in_order_around_the_block(self) -> None:
        observer = _Recorder()
        runtime = fake_runtime(run=mounted_drive_host(completed()), environ=_ENVIRON)

        with managed_session(
            _CONFIG,
            {},
            runtime,
            observer,
            writes=True,
        ) as session:
            observer.events.append("block")

        assert observer.events == [
            "prefetch-start enc",
            "prefetch-end enc True",
            "mount-start enc",
            "mount-end enc True",
            "mounted enc",
            "block",
            "umount-start enc",
            "umount-end enc True",
        ]
        assert [r.success for r in session.umount_results] == [True]

    def test_yields_what_mounting_observed(self) -> None:
        runtime = fake_runtime(run=mounted_drive_host(completed()), environ=_ENVIRON)

        with managed_session(_CONFIG, {}, runtime, writes=False) as session:
            assert session.observations["enc"].mounted is True
            assert session.config.volumes["enc"].path == "/mnt/enc"

    def test_umounts_when_the_block_raises(self) -> None:
        runtime = fake_runtime(run=mounted_drive_host(BUSY), environ=_ENVIRON)

        with (
            pytest.raises(BodyError),
            managed_session(_CONFIG, {}, runtime, writes=False) as session,
        ):
            raise BodyError

        assert session.umount_results == [LOCK_FAILED]

    def test_no_umount_leaves_the_drives_mounted(self) -> None:
        observer = _Recorder()
        runtime = fake_runtime(run=mounted_drive_host(completed()), environ=_ENVIRON)

        with managed_session(
            _CONFIG,
            {},
            runtime,
            observer,
            writes=False,
            umount=False,
        ) as session:
            pass

        assert "umount-start enc" not in observer.events
        assert session.umount_results == []


class TestRunLock:
    def test_a_writing_block_holds_the_lock(self) -> None:
        lock = FakeRunLock()
        runtime = fake_runtime(
            run=mounted_drive_host(completed()),
            environ=_ENVIRON,
            run_lock=lock,
        )

        with managed_session(_CONFIG, {}, runtime, writes=True, mount=False):
            pass

        assert lock.paths == [runtime.run_lock_path()]

    def test_a_read_only_block_that_mounts_nothing_takes_no_lock(self) -> None:
        lock = FakeRunLock()
        config = Config(volumes={"plain": LocalVolume(slug="plain", path="/mnt/p")})
        runtime = fake_runtime(run_lock=lock)

        with managed_session(config, {}, runtime, writes=False):
            pass

        assert lock.paths == []

    def test_a_held_lock_raises_before_anything_is_mounted(self) -> None:
        observer = _Recorder()
        runtime = fake_runtime(
            run=mounted_drive_host(completed()),
            environ=_ENVIRON,
            run_lock=_held_lock,
        )

        with (
            pytest.raises(RunLockError),
            managed_session(_CONFIG, {}, runtime, observer, writes=True),
        ):
            pass  # pragma: no cover - the lock is refused on entry

        assert observer.events == []
