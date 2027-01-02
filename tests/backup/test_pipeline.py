"""
Tests for the run pipeline: run_backup's phases, and the strictness semantics.

:func:`run_backup` runs against the fake NAS of :mod:`tests.nas`, where the volume
``enc`` is a LUKS drive found unlocked and mounted, its lock on exit answering what
each test scripts. :func:`run_checked` takes the preflight result
:func:`check_and_run` computed, so the strictness tests hand it testkit statuses;
the CLI tests drive the whole command against fake hosts.
"""

from collections.abc import Mapping
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path
from typing import override

import pytest

from nbkp.backup.pipeline import (
    PipelineResult,
    RunObserver,
    fatal_sync_errors,
    run_backup,
    run_checked,
    run_failed,
)
from nbkp.config import (
    Config,
    CredentialProvider,
    LocalVolume,
    RsyncSyncConfig,
    SyncEndpoint,
    SyncSlug,
    Volume,
    VolumeSlug,
)
from nbkp.disks import MountObservation, UmountResult
from nbkp.lockfile import LOCK_FILE
from nbkp.policy import Strictness
from nbkp.preflight import (
    DestinationEndpointErrorKind,
    PreflightResult,
    SyncErrorKind,
    SyncStatus,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.runlock import RunLockError, RunLockErrorKind
from nbkp.sync import RunOptions, SyncFailureKind, SyncOutcome, SyncResult
from tests.fakes import (
    FIXED_NOW,
    BodyError,
    FakeCommandRunner,
    FakeRsync,
    FakeRunLock,
    completed,
    fake_runtime,
)
from tests.fixtures.config import rsync_sync
from tests.fixtures.disks import (
    BUSY,
    LOCK_FAILED,
    encrypted_volume,
    locked_drive_host,
    mounted_drive_host,
)
from tests.fixtures.preflight import (
    destination_status,
    dst_ep_status,
    localhost_ssh_status,
    preflight,
    src_ep_status,
    vol_status,
)
from tests.nas import healthy_nas, nas_config


def _chain_config() -> Config:
    """Build ``a`` (v0 → v1) feeding ``b`` (v1 → v2)."""
    vols: dict[str, Volume] = {
        f"v{i}": LocalVolume(slug=f"v{i}", path=f"/v{i}") for i in range(3)
    }
    return Config(
        volumes=vols,
        sync_endpoints={
            f"ep-v{i}": SyncEndpoint(slug=f"ep-v{i}", volume=f"v{i}") for i in range(3)
        },
        syncs={
            "a": RsyncSyncConfig(slug="a", source="ep-v0", destination="ep-v1"),
            "b": RsyncSyncConfig(slug="b", source="ep-v1", destination="ep-v2"),
        },
    )


def _status(config: Config, slug: SyncSlug, *, src_is_there: bool = True) -> SyncStatus:
    ssh = localhost_ssh_status()
    sync = rsync_sync(config, slug)
    src_ep = config.sync_endpoints[sync.source]
    dst_ep = config.sync_endpoints[sync.destination]
    src = src_ep_status(
        src_ep.slug,
        vol_status(src_ep.volume, config, ssh, sentinel_exists=src_is_there),
    )
    return SyncStatus(
        slug=slug,
        config=sync,
        source_endpoint_status=src,
        destination_endpoint_status=dst_ep_status(
            dst_ep.slug,
            vol_status(dst_ep.volume, config, ssh),
        ),
        errors=[] if src_is_there else [SyncErrorKind.SOURCE_ENDPOINT_INACTIVE],
    )


def _infra_broken(status: SyncStatus) -> SyncStatus:
    """Destination not writable: infrastructure, sentinels observed."""
    dst = destination_status(status).model_copy(
        update={"errors": [DestinationEndpointErrorKind.NOT_WRITABLE]},
    )
    return status.model_copy(
        update={
            "destination_endpoint_status": dst,
            "errors": [SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE],
        },
    )


def _independent_config() -> Config:
    """Build ``a`` (v0 → v1) and ``b`` (v0 → v2), which do not depend on each other."""
    chain = _chain_config()
    b = rsync_sync(chain, SyncSlug("b")).model_copy(update={"source": "ep-v0"})
    return chain.model_copy(
        update={"syncs": {"a": rsync_sync(chain, SyncSlug("a")), "b": b}},
    )


def _without_tool(status: SyncStatus) -> SyncStatus:
    return status.model_copy(
        update={"errors": [SyncErrorKind.ENGINE_TOOL_UNAVAILABLE]},
    )


def _run(
    config: Config,
    statuses: dict[SyncSlug, SyncStatus],
    strictness: Strictness,
    rsync: FakeRsync,
) -> PipelineResult:
    return run_checked(
        config,
        preflight({}, statuses),
        RunOptions(
            clock=lambda: datetime(2026, 3, 6, tzinfo=UTC),
            platform="linux",
            resolved_endpoints={},
            strictness=strictness,
            rsync=rsync,
            run_command=FakeCommandRunner(),
        ),
    )


class TestIgnoreInactiveCancellations:
    def test_cancelled_by_inactive_upstream_is_expected(self) -> None:
        """Docs: exit 0 if only inactive syncs were skipped — cascades included."""
        config = _chain_config()
        statuses = {
            SyncSlug("a"): _status(config, SyncSlug("a"), src_is_there=False),
            SyncSlug("b"): _status(config, SyncSlug("b")),
        }

        rsync = FakeRsync()
        pipeline = _run(config, statuses, Strictness.IGNORE_INACTIVE, rsync)

        outcomes = {r.sync_slug: r.failure for r in pipeline.results}
        assert outcomes == {
            "a": SyncFailureKind.INACTIVE,
            "b": SyncFailureKind.UPSTREAM_SKIPPED,
        }
        assert not pipeline.has_preflight_errors
        assert not pipeline.has_sync_failures
        assert rsync.calls == []

    def test_cancelled_by_failed_upstream_is_a_failure(self) -> None:
        config = _chain_config()
        statuses = {
            SyncSlug("a"): _status(config, SyncSlug("a")),
            SyncSlug("b"): _status(config, SyncSlug("b")),
        }
        rsync = FakeRsync([completed(23, stderr="err")])

        pipeline = _run(config, statuses, Strictness.IGNORE_INACTIVE, rsync)

        outcomes = {r.sync_slug: r.failure for r in pipeline.results}
        assert outcomes == {
            "a": SyncFailureKind.RSYNC,
            "b": SyncFailureKind.UPSTREAM_FAILED,
        }
        assert pipeline.has_sync_failures


class TestAttemptedStatuses:
    def test_leave_out_skipped_and_cancelled(self) -> None:
        config = _chain_config()
        statuses = {
            SyncSlug("a"): _status(config, SyncSlug("a"), src_is_there=False),
            SyncSlug("b"): _status(config, SyncSlug("b")),
        }

        pipeline = _run(config, statuses, Strictness.IGNORE_INACTIVE, FakeRsync())

        assert pipeline.attempted_plans() == []

    def test_plan_each_sync_the_run_attempts(self) -> None:
        config = _chain_config()
        statuses = {
            SyncSlug("a"): _status(config, SyncSlug("a")),
            SyncSlug("b"): _status(config, SyncSlug("b")),
        }

        pipeline = _run(config, statuses, Strictness.IGNORE_INACTIVE, FakeRsync())

        assert [plan.sync_slug for plan in pipeline.attempted_plans()] == ["a", "b"]


class TestPreflightAbort:
    @pytest.mark.parametrize(
        ("strictness", "aborts"),
        [
            (Strictness.IGNORE_NONE, True),
            (Strictness.IGNORE_INACTIVE, True),
        ],
    )
    def test_infra_errors(self, strictness: Strictness, *, aborts: bool) -> None:
        config = _chain_config()
        statuses = {
            SyncSlug("a"): _infra_broken(_status(config, SyncSlug("a"))),
            SyncSlug("b"): _status(config, SyncSlug("b")),
        }
        rsync = FakeRsync()

        pipeline = _run(config, statuses, strictness, rsync)

        assert pipeline.has_preflight_errors is aborts
        assert (rsync.synced == []) is aborts

    def test_missing_engine_tool_blocks_only_its_sync(self) -> None:
        config = _independent_config()
        statuses = {
            SyncSlug("a"): _without_tool(_status(config, SyncSlug("a"))),
            SyncSlug("b"): _status(config, SyncSlug("b")),
        }
        rsync = FakeRsync()

        pipeline = _run(config, statuses, Strictness.IGNORE_INACTIVE, rsync)

        assert not pipeline.has_preflight_errors
        assert {r.sync_slug: r.failure for r in pipeline.results} == {
            "a": SyncFailureKind.PREFLIGHT,
            "b": None,
        }
        assert rsync.synced == ["b"]
        assert pipeline.has_sync_failures

    def test_missing_engine_tool_aborts_under_ignore_none(self) -> None:
        config = _independent_config()
        statuses = {
            SyncSlug("a"): _without_tool(_status(config, SyncSlug("a"))),
            SyncSlug("b"): _status(config, SyncSlug("b")),
        }

        pipeline = _run(config, statuses, Strictness.IGNORE_NONE, FakeRsync())

        assert pipeline.has_preflight_errors

    def test_missing_engine_tool_does_not_hide_an_error_that_aborts(self) -> None:
        config = _independent_config()
        broken = _infra_broken(_status(config, SyncSlug("a")))
        both = broken.model_copy(
            update={
                "errors": [SyncErrorKind.ENGINE_TOOL_UNAVAILABLE, *broken.errors],
            },
        )

        pipeline = _run(
            config,
            {SyncSlug("a"): both, SyncSlug("b"): _status(config, SyncSlug("b"))},
            Strictness.IGNORE_INACTIVE,
            FakeRsync(),
        )

        assert pipeline.has_preflight_errors

    def test_abort_reports_no_sync_failure(self) -> None:
        """No sync ran, so none failed: the abort is has_preflight_errors."""
        config = _chain_config()
        statuses = {
            SyncSlug("a"): _infra_broken(_status(config, SyncSlug("a"))),
            SyncSlug("b"): _status(config, SyncSlug("b")),
        }

        pipeline = _run(config, statuses, Strictness.IGNORE_INACTIVE, FakeRsync())

        assert pipeline.has_preflight_errors
        assert pipeline.results == []
        assert not pipeline.has_sync_failures


class TestFatalSyncErrors:
    def test_lists_only_the_syncs_fatal_under_the_strictness(self) -> None:
        config = _chain_config()
        statuses = {
            SyncSlug("a"): _status(config, SyncSlug("a"), src_is_there=False),
            SyncSlug("b"): _infra_broken(_status(config, SyncSlug("b"))),
        }

        assert fatal_sync_errors(statuses, Strictness.IGNORE_INACTIVE) == {
            "b": [SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE],
        }
        assert fatal_sync_errors(statuses, Strictness.IGNORE_NONE) == {
            "a": [SyncErrorKind.SOURCE_ENDPOINT_INACTIVE],
            "b": [SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE],
        }

    def test_a_disabled_sync_is_never_fatal(self) -> None:
        """
        Under ignore-none, a disabled sync is not reported as offending.

        An inactive sync aborts the run, but a disabled one must not be reported.
        """
        config = _chain_config()
        disabled = _status(config, SyncSlug("a")).model_copy(
            update={"errors": [SyncErrorKind.DISABLED]},
        )

        assert (
            fatal_sync_errors({SyncSlug("a"): disabled}, Strictness.IGNORE_NONE) == {}
        )


class TestRunFailed:
    def _pipeline(
        self,
        *,
        aborted: bool = False,
        failed: bool = False,
    ) -> PipelineResult:
        return PipelineResult(
            preflight=preflight({}, {}),
            results=[],
            has_preflight_errors=aborted,
            has_sync_failures=failed,
        )

    def test_a_clean_run_succeeds(self) -> None:
        ok = UmountResult(VolumeSlug("enc"), success=True)
        assert not run_failed(self._pipeline(), [ok], Strictness.IGNORE_NONE)

    @pytest.mark.parametrize(("aborted", "failed"), [(True, True), (False, True)])
    def test_abort_or_sync_failure_fails(self, *, aborted: bool, failed: bool) -> None:
        pipeline = self._pipeline(aborted=aborted, failed=failed)
        assert run_failed(pipeline, [], Strictness.IGNORE_INACTIVE)

    def test_a_volume_left_mounted_fails_a_successful_run(self) -> None:
        stuck = UmountResult(VolumeSlug("enc"), success=False)
        assert run_failed(self._pipeline(), [stuck], Strictness.IGNORE_INACTIVE)


_ENVIRON = {"NBKP_PASSPHRASE_ENC": "secret"}


def _config() -> Config:
    config = nas_config()
    return config.model_copy(
        update={
            "volumes": {**config.volumes, "enc": encrypted_volume()},
            "credential_provider": CredentialProvider.ENV,
        },
    )


def _options(config: Config, rsync: FakeRsync, run: FakeCommandRunner) -> RunOptions:
    return RunOptions(
        clock=lambda: FIXED_NOW,
        platform="linux",
        resolved_endpoints=resolve_all_endpoints(config),
        rsync=rsync,
        run_command=run,
    )


class _Recorder(RunObserver):
    def __init__(self) -> None:
        self.events: list[str] = []

    @override
    def on_prefetch_start(self, passphrase_id: str) -> None:
        self.events.append("prefetch")

    @override
    def on_mount_start(self, slug: str) -> None:
        self.events.append(f"mount {slug}")

    @override
    def on_mounted(
        self,
        config: Config,
        observations: Mapping[VolumeSlug, MountObservation],
    ) -> None:
        self.events.append("mounted")

    @override
    def on_check_start(self, label: str) -> None:
        if not self.events or self.events[-1] != "checks":
            self.events.append("checks")

    @override
    def on_checks_done(self, config: Config, preflight: PreflightResult) -> None:
        self.events.append("checks-done")

    @override
    def on_sync_start(self, slug: str) -> None:
        self.events.append(f"sync {slug}")

    @override
    def on_sync_end(self, slug: str, result: SyncResult) -> None:
        self.events.append(f"synced {slug} {result.outcome.value}")

    @override
    def on_umount_start(self, slug: str) -> None:
        self.events.append(f"umount {slug}")


def _held_lock(path: Path) -> AbstractContextManager[None]:
    """Refuse the run lock, as when another command holds it."""
    raise RunLockError(RunLockErrorKind.RUN_IN_PROGRESS, path)


class TestRunBackup:
    def test_runs_every_phase_in_order(self, tmp_path: Path) -> None:
        config = _config()
        run = healthy_nas(mounted_drive_host(completed()))
        observer = _Recorder()

        outcome = run_backup(
            config,
            _options(config, FakeRsync(), run),
            fake_runtime(run=run, environ=_ENVIRON),
            observer,
            lock_file=tmp_path / LOCK_FILE,
        )

        assert observer.events == [
            "prefetch",
            "mount enc",
            "mounted",
            "checks",
            "checks-done",
            "sync photos",
            "synced photos success",
            "umount enc",
        ]
        assert not outcome.failed
        assert [r.outcome for r in outcome.pipeline.results] == [SyncOutcome.SUCCESS]

    def test_holds_the_run_lock_for_a_real_run(self, tmp_path: Path) -> None:
        config = _config()
        run = healthy_nas(mounted_drive_host(completed()))
        lock = FakeRunLock()
        runtime = fake_runtime(run=run, environ=_ENVIRON, run_lock=lock)

        run_backup(
            config,
            _options(config, FakeRsync(), run),
            runtime,
            lock_file=tmp_path / LOCK_FILE,
        )

        assert lock.paths == [runtime.run_lock_path()]

    def test_a_held_lock_stops_the_run_before_anything_is_mounted(
        self,
        tmp_path: Path,
    ) -> None:
        config = _config()
        run = healthy_nas(mounted_drive_host(completed()))
        observer = _Recorder()

        with pytest.raises(RunLockError):
            run_backup(
                config,
                _options(config, FakeRsync(), run),
                fake_runtime(run=run, environ=_ENVIRON, run_lock=_held_lock),
                observer,
                lock_file=tmp_path / LOCK_FILE,
            )

        assert observer.events == []

    def test_a_failed_umount_fails_a_successful_run(self, tmp_path: Path) -> None:
        config = _config()
        run = healthy_nas(mounted_drive_host(BUSY))

        outcome = run_backup(
            config,
            _options(config, FakeRsync(), run),
            fake_runtime(run=run, environ=_ENVIRON),
            lock_file=tmp_path / LOCK_FILE,
        )

        assert outcome.umount_results == [LOCK_FAILED]
        assert outcome.failed

    def test_a_run_that_raises_still_umounts(self, tmp_path: Path) -> None:
        config = _config()
        run = healthy_nas(mounted_drive_host(completed()))
        observer = _Recorder()

        with pytest.raises(BodyError):
            run_backup(
                config,
                _options(config, FakeRsync(responses=[BodyError()]), run),
                fake_runtime(run=run, environ=_ENVIRON),
                observer,
                lock_file=tmp_path / LOCK_FILE,
            )

        assert observer.events[-1] == "umount enc"

    def test_no_mount_leaves_the_drives_alone(self, tmp_path: Path) -> None:
        config = _config()
        run = healthy_nas(mounted_drive_host(completed()))
        observer = _Recorder()

        run_backup(
            config,
            _options(config, FakeRsync(), run),
            fake_runtime(run=run, environ=_ENVIRON),
            observer,
            mount=False,
            lock_file=tmp_path / LOCK_FILE,
        )

        assert "mount enc" not in observer.events
        assert "umount enc" not in observer.events


class TestRetryableCommands:
    def test_only_the_udisks_actions_and_the_flush_are_never_retried(
        self,
        tmp_path: Path,
    ) -> None:
        """
        Every probe a run makes is declared idempotent; udisks' actions are not.

        Nor is the flush: a second one no longer reports what the first one did.
        """
        config = _config()
        run = healthy_nas(locked_drive_host())

        run_backup(
            config,
            _options(config, FakeRsync(), run),
            fake_runtime(run=run, environ=_ENVIRON),
            lock_file=tmp_path / LOCK_FILE,
        )

        assert {tuple(c.cmd[:2]) for c in run.calls if not c.idempotent} == {
            ("udisksctl", "unlock"),
            ("udisksctl", "mount"),
            ("udisksctl", "unmount"),
            ("udisksctl", "lock"),
            ("sync", "-f"),
        }
