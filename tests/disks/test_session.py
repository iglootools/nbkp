"""
Tests for nbkp.disks.session: the whole session, and its mount-and-umount core.

In the session tests, the volume ``enc`` is a LUKS drive found unlocked and
mounted; on exit the umount succeeds and the lock answers what each test scripts.
The ``managed_mount`` and ``mount_phase`` tests use two encrypted volumes, only one
of them plugged in.
"""

from collections.abc import Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import override

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    CredentialId,
    CredentialProvider,
    LocalVolume,
    LuksEncryptionConfig,
    UdisksMountConfig,
    UmountPolicy,
    VolumeSlug,
)
from nbkp.credentials import (
    CredentialError,
    CredentialErrorKind,
    CredentialFn,
    CredentialPrefetch,
)
from nbkp.disks import (
    KeepReason,
    MountObservation,
    MountObserver,
    MountResult,
    UmountResult,
    managed_session,
)
from nbkp.disks.session import managed_mount, mount_phase
from nbkp.runlock import RunLockError, RunLockErrorKind
from tests.fakes import (
    BodyError,
    FakeCommandRunner,
    FakeRunLock,
    completed,
    fake_runtime,
)
from tests.fixtures.disks import (
    BUSY,
    LOCK_FAILED,
    UUID,
    encrypted_volume,
    locked_drive_host,
    mounted_drive_host,
)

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
    def on_prefetch_end(self, passphrase_id: str, result: CredentialPrefetch) -> None:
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
        observations: Mapping[VolumeSlug, MountObservation],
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
            assert session.observations[VolumeSlug("enc")].mounted is True
            assert session.config.volumes[VolumeSlug("enc")].path == "/mnt/enc"

    def test_umounts_when_the_block_raises(self) -> None:
        runtime = fake_runtime(run=mounted_drive_host(BUSY), environ=_ENVIRON)

        with (
            pytest.raises(BodyError),
            managed_session(_CONFIG, {}, runtime, writes=False) as session,
        ):
            raise BodyError

        # Only the body raises BodyError, so session is bound once pytest.raises
        # swallows it; ty cannot tell that entering the session does not.
        assert session.umount_results == [LOCK_FAILED]  # ty: ignore[possibly-unresolved-reference]

    def test_umount_never_leaves_the_drives_mounted(self) -> None:
        runtime = fake_runtime(run=mounted_drive_host(completed()), environ=_ENVIRON)

        with managed_session(
            _CONFIG,
            {},
            runtime,
            writes=False,
            umount=UmountPolicy.NEVER,
        ) as session:
            pass

        assert session.umount_results == [
            UmountResult(VolumeSlug("enc"), success=True, kept=KeepReason.UMOUNT_NEVER),
        ]


def _session(
    run: FakeCommandRunner,
    policy: UmountPolicy = UmountPolicy.RESTORE,
    *,
    override: UmountPolicy | None = None,
) -> list[UmountResult]:
    """Return what unmounting ``enc``, whose policy is *policy*, gave."""
    config = _CONFIG.model_copy(
        update={"volumes": {"enc": encrypted_volume(umount=policy)}},
    )
    runtime = fake_runtime(run=run, environ=_ENVIRON)
    with managed_session(
        config,
        {},
        runtime,
        writes=False,
        umount=override,
    ) as session:
        pass
    return session.umount_results


class TestUmountPolicy:
    def test_a_drive_nbkp_unlocked_and_mounted_is_unmounted_and_locked(self) -> None:
        run = locked_drive_host()

        assert _session(run) == [UmountResult(VolumeSlug("enc"), success=True)]
        assert _udisks_steps(run) == ["unlock", "mount", "unmount", "lock"]

    def test_a_drive_found_mounted_is_left_alone(self) -> None:
        run = mounted_drive_host(completed())

        assert _session(run) == [
            UmountResult(
                VolumeSlug("enc"),
                success=True,
                kept=KeepReason.FOUND_MOUNTED,
            ),
        ]
        assert _udisks_steps(run) == []

    def test_a_drive_found_unlocked_is_unmounted_but_not_locked(self) -> None:
        mounted = completed(stdout="/dev/mapper/luks-enc /mnt/enc\n")
        run = (
            FakeCommandRunner()
            .on("lsblk", returns=completed(stdout=f"sdb part\nluks-{UUID} crypt\n"))
            .on("findmnt", "--source", returns=[completed(1), mounted])
        )

        assert _session(run) == [
            UmountResult(
                VolumeSlug("enc"),
                success=True,
                kept=KeepReason.FOUND_UNLOCKED,
            ),
        ]
        assert _udisks_steps(run) == ["mount", "unmount"]

    def test_an_unencrypted_drive_is_not_said_to_be_left_unlocked(self) -> None:
        run = FakeCommandRunner().on(
            "findmnt",
            "--source",
            returns=[completed(1), completed(stdout="/dev/sdb1 /mnt/plain\n")],
        )
        plain = LocalVolume(slug="plain", mount=UdisksMountConfig(device_uuid=UUID))
        runtime = fake_runtime(run=run, environ=_ENVIRON)

        with managed_session(
            Config(volumes={"plain": plain}),
            {},
            runtime,
            writes=False,
        ) as session:
            pass

        assert session.umount_results == [
            UmountResult(VolumeSlug("plain"), success=True),
        ]
        assert _udisks_steps(run) == ["mount", "unmount"]

    def test_a_drive_that_is_absent_needs_nothing(self) -> None:
        run = FakeCommandRunner().on("test", "-e", returns=completed(1))

        assert _session(run) == [
            UmountResult(VolumeSlug("enc"), success=True, kept=KeepReason.NOT_TOUCHED),
        ]

    def test_a_drive_whose_mount_failed_is_locked_again(self) -> None:
        run = locked_drive_host().on("udisksctl", "mount", returns=BUSY)

        assert _session(run) == [UmountResult(VolumeSlug("enc"), success=True)]
        assert _udisks_steps(run)[0] == "unlock"
        assert _udisks_steps(run)[-1] == "lock"

    def test_a_step_done_again_does_not_change_how_the_drive_was_found(self) -> None:
        """The second try finds the drive unlocked: by the first, not by the user."""
        run = locked_drive_host().on(
            "udisksctl",
            "unlock",
            returns=completed(
                1,
                stderr="Message recipient disconnected from message bus",
            ),
        )

        assert _session(run) == [UmountResult(VolumeSlug("enc"), success=True)]
        assert _udisks_steps(run) == ["unlock", "mount", "unmount", "lock"]

    def test_the_option_overrides_the_config(self) -> None:
        run = mounted_drive_host(completed())

        assert _session(run, override=UmountPolicy.ALWAYS) == [
            UmountResult(VolumeSlug("enc"), success=True),
        ]
        assert _udisks_steps(run) == ["unmount", "lock"]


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


_ONLINE_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_OFFLINE_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _config() -> Config:
    """Two encrypted volumes; only ``online``'s drive is plugged in."""
    return Config(
        volumes={
            "online": LocalVolume(
                slug="online",
                path="/mnt/online",
                mount=UdisksMountConfig(
                    device_uuid=_ONLINE_UUID,
                    encryption=LuksEncryptionConfig(passphrase_id="online-luks"),
                    umount=UmountPolicy.ALWAYS,
                ),
            ),
            "offline": LocalVolume(
                slug="offline",
                path="/mnt/offline",
                mount=UdisksMountConfig(
                    device_uuid=_OFFLINE_UUID,
                    encryption=LuksEncryptionConfig(passphrase_id="offline-luks"),
                ),
            ),
        },
    )


def _online_drive() -> FakeCommandRunner:
    """Only ``online``'s drive is plugged in; it is unlocked and mounted."""
    return (
        FakeCommandRunner()
        .on("test", "-e", f"/dev/disk/by-uuid/{_ONLINE_UUID}", returns=completed(0))
        .on("test", "-e", returns=completed(1))
        .on(
            "lsblk",
            "-rno",
            "NAME,TYPE",
            f"/dev/disk/by-uuid/{_ONLINE_UUID}",
            returns=completed(0, "sdb part\nluks-online crypt\n"),
        )
        .on("lsblk", returns=completed(32))
        .on("findmnt", returns=completed(0, "/dev/sdb1 /mnt/online\n"))
    )


def _udisks_steps(run: FakeCommandRunner) -> list[str]:
    return [cmd[1] for cmd in run.commands_starting_with("udisksctl")]


def _recording_passphrase_fn(calls: list[str]) -> CredentialFn:
    """Return a ``passphrase_fn`` that records the ids it is asked for."""

    def passphrase_fn(passphrase_id: CredentialId) -> SecretStr:
        calls.append(passphrase_id)
        return SecretStr("secret")

    return passphrase_fn


class TestPassphrasePrefetch:
    def test_retrieves_offline_volume_passphrase_before_mounting(self) -> None:
        """
        Every configured passphrase is read up front, plugged in or not.

        The point of prefetching: an OS secret store gates access per item,
        so reading only the online drive's passphrase would leave the offline
        one un-approved and block the next run.
        """
        run = _online_drive()
        # Each retrieval records how many host commands had run by then.
        retrievals: list[tuple[str, int]] = []

        def passphrase_fn(passphrase_id: CredentialId) -> SecretStr:
            retrievals.append((passphrase_id, len(run.calls)))
            return SecretStr("secret")

        with managed_mount(
            _config(),
            {},
            passphrase_fn,
            umount=UmountPolicy.NEVER,
            run=run,
        ):
            pass

        # Both ids retrieved, in id order, before the first device is probed.
        # The already-unlocked online volume needs no passphrase of its own,
        # so every retrieval here comes from the prefetch pass.
        assert retrievals == [("offline-luks", 0), ("online-luks", 0)]
        assert [cmd[2] for cmd in run.commands_starting_with("test", "-e")] == [
            f"/dev/disk/by-uuid/{_ONLINE_UUID}",
            f"/dev/disk/by-uuid/{_OFFLINE_UUID}",
        ]

    def test_prefetch_ignores_the_names_filter(self) -> None:
        calls: list[str] = []
        run = FakeCommandRunner().on("test", "-e", returns=completed(1))

        with managed_mount(
            _config(),
            {},
            _recording_passphrase_fn(calls),
            names=[VolumeSlug("online")],
            umount=UmountPolicy.NEVER,
            run=run,
        ):
            pass

        assert calls == ["offline-luks", "online-luks"]

    def test_no_prefetch_when_mounting_is_disabled(self) -> None:
        calls: list[str] = []
        run = FakeCommandRunner()

        with managed_mount(
            _config(),
            {},
            _recording_passphrase_fn(calls),
            mount=False,
            run=run,
        ):
            pass

        assert calls == []
        assert run.commands == []

    def test_prefetch_failure_does_not_abort_the_mount_phase(self) -> None:
        def passphrase_fn(pid: CredentialId) -> SecretStr:
            raise CredentialError(CredentialErrorKind.NOT_FOUND, credential_id=pid)

        run = FakeCommandRunner().on("test", "-e", returns=completed(1))
        with managed_mount(
            _config(),
            {},
            passphrase_fn,
            umount=UmountPolicy.NEVER,
            run=run,
        ) as (
            resolved_config,
            observations,
        ):
            assert resolved_config is not None
            assert set(observations) == {"online", "offline"}


class TestMountPhase:
    def test_prefetches_every_passphrase_then_mounts_only_named_volumes(
        self,
    ) -> None:
        calls: list[str] = []
        run = FakeCommandRunner().on("test", "-e", returns=completed(1))

        results = mount_phase(
            _config(),
            {},
            passphrase_fn=_recording_passphrase_fn(calls),
            names=[VolumeSlug("online")],
            run=run,
        )

        assert calls == ["offline-luks", "online-luks"]
        assert [r.volume_slug for r in results] == ["online"]
        assert run.commands_starting_with("udisksctl") == []


class TestUmountOnInterruption:
    """Regression: an interruption during mounting left drives unlocked."""

    def _interrupted(self, interrupt: BaseException) -> list[str]:
        """Return the udisks steps run when *interrupt* stops the mount phase."""
        run = _online_drive()

        def on_mount_end(_slug: str, _result: object) -> None:
            raise interrupt

        with (
            pytest.raises(type(interrupt)),
            managed_mount(
                _config(),
                {},
                _recording_passphrase_fn([]),
                on_mount_end=on_mount_end,
                run=run,
            ),
        ):
            pass
        return _udisks_steps(run)

    def test_ctrl_c_during_mount_still_umounts(self) -> None:
        # The online drive was already mounted: nothing to mount, then the
        # umount phase unmounts and locks it.
        assert self._interrupted(KeyboardInterrupt()) == ["unmount", "lock"]

    def test_callback_exception_during_mount_still_umounts(self) -> None:
        assert self._interrupted(RuntimeError("display crashed")) == [
            "unmount",
            "lock",
        ]

    def test_umount_false_is_respected_even_on_interruption(self) -> None:
        run = _online_drive()

        def interrupt_prefetch(_passphrase_id: str) -> None:
            raise KeyboardInterrupt

        with (
            pytest.raises(KeyboardInterrupt),
            managed_mount(
                _config(),
                {},
                _recording_passphrase_fn([]),
                umount=UmountPolicy.NEVER,
                on_prefetch_start=interrupt_prefetch,
                run=run,
            ),
        ):
            pass
        assert run.commands == []
