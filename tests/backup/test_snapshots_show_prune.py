"""
Tests for show_all_syncs / prune_all_syncs and their outcome decisions.

Each takes the preflight statuses ``snapshots show|prune`` computed, so the
tests hand them testkit statuses for the syncs of ``tests.nas`` and script
the NAS's answers (``ls``, ``readlink``, ``btrfs``) on a FakeCommandRunner.
"""

import subprocess

from nbkp.backup.snapshots_disposition import failed_in_preflight, has_errors
from nbkp.backup.snapshots_models import (
    PruneResult,
    ShowResult,
    SnapshotErrorKind,
    SnapshotResultError,
    SnapshotSkipReason,
)
from nbkp.backup.snapshots_prune import prune_all_syncs
from nbkp.backup.snapshots_show import show_all_syncs
from nbkp.config import Config, RetentionConfig, SyncSlug
from nbkp.policy import Strictness
from nbkp.preflight import (
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
    SyncErrorKind,
    SyncStatus,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.snapshotengine.errors import SnapshotOp
from tests.fakes import FakeCommandRunner, completed
from tests.fixtures.preflight import (
    destination_status,
    local_vol_statuses,
    localhost_ssh_status,
    source_status,
    src_ep_status,
    sync_status,
    vol_status,
)
from tests.nas import nas_config

OLD = "2026-03-01T10:00:00.000Z"
MID = "2026-03-04T10:00:00.000Z"
NEW = "2026-03-06T14:30:00.000Z"
SNAPSHOTS = "/backup/photos/snapshots"


def _listing(*names: str) -> subprocess.CompletedProcess[str]:
    return completed(stdout="".join(f"{name}\n" for name in names))


def active_statuses(config: Config) -> dict[SyncSlug, SyncStatus]:
    vols = local_vol_statuses(config)
    return {name: sync_status(config, vols, name) for name in config.syncs}


def _with_errors(
    status: DestinationEndpointStatus,
    errors: list[DestinationEndpointErrorKind],
) -> DestinationEndpointStatus:
    return status.model_copy(update={"errors": errors})


def infra_error_statuses(config: Config) -> dict[SyncSlug, SyncStatus]:
    """Destination snapshots/ missing: an infrastructure error, not inactivity."""
    return {
        name: ss.model_copy(
            update={
                "destination_endpoint_status": _with_errors(
                    destination_status(ss),
                    [DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND],
                ),
                "errors": [SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE],
            },
        )
        for name, ss in active_statuses(config).items()
    }


def inactive_statuses(config: Config) -> dict[SyncSlug, SyncStatus]:
    """Source volume missing: expected inactivity."""
    return {
        name: ss.model_copy(
            update={
                "source_endpoint_status": src_ep_status(
                    source_status(ss).endpoint_slug,
                    vol_status(
                        source_status(ss).volume_status.slug,
                        config,
                        localhost_ssh_status(),
                        sentinel_exists=False,
                    ),
                ),
                "errors": [SyncErrorKind.SOURCE_ENDPOINT_INACTIVE],
            },
        )
        for name, ss in active_statuses(config).items()
    }


_BTRFS = nas_config(snapshots="btrfs", retention_rules=RetentionConfig(last=2))


def _nas_with(*listings: tuple[str, ...], latest: str = NEW) -> FakeCommandRunner:
    """``ls`` of the snapshots answers each of *listings* in turn."""
    return (
        FakeCommandRunner()
        .on("ls", returns=[_listing(*names) for names in listings])
        .on("readlink", returns=completed(stdout=f"snapshots/{latest}\n"))
    )


def _show(
    run: FakeCommandRunner,
    statuses: dict[SyncSlug, SyncStatus] | None = None,
    *,
    config: Config = _BTRFS,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
) -> list[ShowResult]:
    return show_all_syncs(
        config,
        statuses if statuses is not None else active_statuses(config),
        resolved_endpoints=resolve_all_endpoints(config),
        strictness=strictness,
        run=run,
    )


def _prune(
    run: FakeCommandRunner,
    statuses: dict[SyncSlug, SyncStatus] | None = None,
    *,
    config: Config = _BTRFS,
    dry_run: bool = False,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
    only_syncs: list[SyncSlug] | None = None,
) -> list[PruneResult]:
    return prune_all_syncs(
        config,
        statuses if statuses is not None else active_statuses(config),
        dry_run=dry_run,
        only_syncs=only_syncs,
        resolved_endpoints=resolve_all_endpoints(config),
        strictness=strictness,
        run=run,
    )


class TestPrune:
    def test_deletes_the_oldest_beyond_the_limit(self) -> None:
        run = _nas_with((OLD, MID, NEW), (MID, NEW))

        [result] = _prune(run)

        assert result == PruneResult(
            sync_slug=SyncSlug("photos"),
            deleted=(f"{SNAPSHOTS}/{OLD}",),
            kept=2,
            dry_run=False,
        )
        assert run.commands_starting_with("btrfs") == [
            ["btrfs", "property", "set", f"{SNAPSHOTS}/{OLD}", "ro", "false"],
            ["btrfs", "subvolume", "delete", f"{SNAPSHOTS}/{OLD}"],
        ]

    def test_dry_run_deletes_nothing(self) -> None:
        run = _nas_with((OLD, MID, NEW))

        [result] = _prune(run, dry_run=True)

        assert (result.deleted, result.dry_run) == ((f"{SNAPSHOTS}/{OLD}",), True)
        assert run.commands_starting_with("btrfs") == []

    def test_dry_run_keeps_every_snapshot(self) -> None:
        """
        A dry run deletes nothing, so every snapshot is still kept.

        The listing already holds the would-be-deleted ones (it used to count them
        twice, 4 kept of 3).
        """
        [result] = _prune(_nas_with((OLD, MID, NEW)), dry_run=True)

        assert result.kept == 3

    def test_sync_without_snapshots_is_skipped(self) -> None:
        run = FakeCommandRunner()

        [result] = _prune(run, config=nas_config())

        assert result.skip_reason is SnapshotSkipReason.NO_SNAPSHOTS
        assert run.calls == []

    def test_failed_delete_is_reported(self) -> None:
        run = _nas_with((OLD, MID, NEW)).on(
            "btrfs",
            "subvolume",
            "delete",
            returns=completed(1, stderr="Permission denied"),
        )

        [result] = _prune(run)

        assert result.skip_reason is None
        assert result.error == SnapshotResultError(
            kind=SnapshotErrorKind.OPERATION_FAILED,
            operation=SnapshotOp.DELETE,
            path=f"{SNAPSHOTS}/{OLD}",
            message="Permission denied; the snapshot was made read-only again",
        )

    def test_delete_failing_partway_reports_what_was_deleted(self) -> None:
        """
        With 4 snapshots and a limit of 2, the second deletion fails.

        The first is gone, and the remaining 3 are counted afresh.
        """
        older = "2026-02-01T10:00:00.000Z"
        run = _nas_with((older, OLD, MID, NEW), (OLD, MID, NEW)).on(
            "btrfs",
            "subvolume",
            "delete",
            returns=[completed(0), completed(1, stderr="Permission denied")],
        )

        [result] = _prune(run)

        assert result.deleted == (f"{SNAPSHOTS}/{older}",)
        assert result.kept == 3
        assert result.error == SnapshotResultError(
            kind=SnapshotErrorKind.OPERATION_FAILED,
            operation=SnapshotOp.DELETE,
            path=f"{SNAPSHOTS}/{OLD}",
            message="Permission denied; the snapshot was made read-only again",
        )

    def test_count_failing_after_prune_keeps_the_deleted_snapshots(self) -> None:
        """A re-listing that fails must not report the deletions as none."""
        run = (
            FakeCommandRunner()
            .on(
                "ls",
                returns=[_listing(OLD, MID, NEW), OSError("connection failed")],
            )
            .on("readlink", returns=completed(stdout=f"snapshots/{NEW}\n"))
        )

        [result] = _prune(run)

        assert result.deleted == (f"{SNAPSHOTS}/{OLD}",)
        assert result.kept is None
        assert result.error == SnapshotResultError(
            kind=SnapshotErrorKind.OPERATION_FAILED,
            operation=SnapshotOp.LIST,
            path=SNAPSHOTS,
            message="connection failed",
        )

    def test_count_failing_after_failed_delete_is_unknown_not_zero(self) -> None:
        run = (
            FakeCommandRunner()
            .on(
                "ls",
                returns=[_listing(OLD, MID, NEW), OSError("connection failed")],
            )
            .on("readlink", returns=completed(stdout=f"snapshots/{NEW}\n"))
            .on(
                "btrfs",
                "subvolume",
                "delete",
                returns=completed(1, stderr="Permission denied"),
            )
        )

        [result] = _prune(run)

        assert result.kept is None
        assert result.error is not None
        assert result.error.operation is SnapshotOp.DELETE

    def test_infra_errors_fail_by_default(self) -> None:
        run = FakeCommandRunner()

        [result] = _prune(run, infra_error_statuses(_BTRFS))

        assert result.skip_reason is None
        assert result.error == SnapshotResultError(
            kind=SnapshotErrorKind.PREFLIGHT_ERRORS,
            preflight_errors=(SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE,),
        )
        assert run.calls == []

    def test_hard_link_snapshots_are_deleted_with_rm(self) -> None:
        config = nas_config(
            snapshots="hard-link",
            retention_rules=RetentionConfig(last=2),
        )
        run = _nas_with((OLD, MID, NEW), (MID, NEW)).on("rm", returns=completed())

        [result] = _prune(run, config=config)

        assert (result.deleted, result.kept) == ((f"{SNAPSHOTS}/{OLD}",), 2)
        assert run.commands_starting_with("rm") == [["rm", "-rf", f"{SNAPSHOTS}/{OLD}"]]

    def test_sync_without_keep_is_skipped_and_counted(self) -> None:
        config = nas_config(snapshots="btrfs")

        [result] = _prune(_nas_with((OLD, MID, NEW)), config=config)

        assert result == PruneResult(
            sync_slug=SyncSlug("photos"),
            deleted=(),
            kept=3,
            dry_run=False,
            skip_reason=SnapshotSkipReason.NO_RETENTION,
        )

    def test_listing_failure_without_keep_is_an_error(self) -> None:
        """Not ``kept: 0``: an unreadable destination must not pass for empty."""
        config = nas_config(snapshots="btrfs")
        run = FakeCommandRunner().on("ls", returns=OSError("connection failed"))

        [result] = _prune(run, config=config)

        assert result.skip_reason is SnapshotSkipReason.NO_RETENTION
        assert result.error == SnapshotResultError(
            kind=SnapshotErrorKind.OPERATION_FAILED,
            operation=SnapshotOp.LIST,
            path=SNAPSHOTS,
            message="connection failed",
        )
        assert has_errors([result])

    def test_only_selected_syncs(self) -> None:
        config = nas_config(
            snapshots="btrfs",
            retention_rules=RetentionConfig(last=2),
            syncs=("a", "b"),
        )
        run = FakeCommandRunner()

        results = _prune(run, config=config, only_syncs=[SyncSlug("b")])

        assert [r.sync_slug for r in results] == ["b"]
        assert all("/backup/a" not in " ".join(cmd) for cmd in run.commands)


class TestShow:
    def test_lists_the_snapshots_and_latest(self) -> None:
        [result] = _show(_nas_with((OLD, NEW)))

        assert result.sync_slug == "photos"
        assert result.snapshot_mode == "btrfs"
        assert [s.name for s in result.snapshots] == [OLD, NEW]
        assert result.latest is not None
        assert result.latest.name == NEW
        assert result.retention_rules == RetentionConfig(last=2)
        assert (result.skip_reason, result.error) == (None, None)

    def test_sync_without_snapshots_is_skipped(self) -> None:
        run = FakeCommandRunner()

        [result] = _show(run, config=nas_config())

        assert result.skip_reason is SnapshotSkipReason.NO_SNAPSHOTS
        assert run.calls == []

    def test_inactive_sync_is_skipped(self) -> None:
        run = FakeCommandRunner()

        [result] = _show(run, inactive_statuses(_BTRFS))

        assert result.skip_reason is SnapshotSkipReason.INACTIVE
        assert result.skipped
        assert run.calls == []

    def test_inactive_sync_fails_under_ignore_none(self) -> None:
        [result] = _show(
            FakeCommandRunner(),
            inactive_statuses(_BTRFS),
            strictness=Strictness.IGNORE_NONE,
        )

        assert result.error == SnapshotResultError(
            kind=SnapshotErrorKind.INACTIVE,
            preflight_errors=(SyncErrorKind.SOURCE_ENDPOINT_INACTIVE,),
        )

    def test_disabled_sync_skipped_under_ignore_none(self) -> None:
        """A disabled sync is never fatal, under any strictness."""
        disabled = {
            name: status.model_copy(update={"errors": [SyncErrorKind.DISABLED]})
            for name, status in active_statuses(_BTRFS).items()
        }

        [result] = _show(
            FakeCommandRunner(),
            disabled,
            strictness=Strictness.IGNORE_NONE,
        )

        assert result.skip_reason is SnapshotSkipReason.INACTIVE
        assert result.error is None

    def test_infra_errors_fail(self) -> None:
        """A sync broken by infrastructure errors is not silently skipped."""
        [result] = _show(FakeCommandRunner(), infra_error_statuses(_BTRFS))

        assert result.skip_reason is None
        assert result.error is not None
        assert result.error.kind is SnapshotErrorKind.PREFLIGHT_ERRORS

    def test_listing_failure_is_reported(self) -> None:
        run = FakeCommandRunner().on("ls", returns=OSError("connection failed"))

        [result] = _show(run)

        assert result.error == SnapshotResultError(
            kind=SnapshotErrorKind.OPERATION_FAILED,
            operation=SnapshotOp.LIST,
            path=SNAPSHOTS,
            message="connection failed",
        )


class TestOutcome:
    def _active(self) -> dict[SyncSlug, SyncStatus]:
        return active_statuses(_BTRFS)

    def test_no_errors(self) -> None:
        results = [
            ShowResult(
                sync_slug=SyncSlug("photos"),
                snapshot_mode="btrfs",
                snapshots=(),
                latest=None,
                retention_rules=None,
            ),
        ]
        assert not has_errors(results)
        assert not failed_in_preflight(results, self._active())

    def test_preflight_errors_point_at_troubleshoot(self) -> None:
        statuses = infra_error_statuses(_BTRFS)
        [result] = _show(FakeCommandRunner(), statuses)

        assert has_errors([result])
        assert failed_in_preflight([result], statuses)

    def test_failed_operation_is_not_a_preflight_failure(self) -> None:
        """Troubleshoot explains preflight findings, not a failed delete."""
        failed = PruneResult(
            sync_slug=SyncSlug("photos"),
            deleted=(),
            kept=0,
            dry_run=False,
            error=SnapshotResultError(
                kind=SnapshotErrorKind.OPERATION_FAILED,
                operation=SnapshotOp.DELETE,
                path=f"{SNAPSHOTS}/{OLD}",
                message="Permission denied",
            ),
        )

        assert has_errors([failed])
        assert not failed_in_preflight([failed], self._active())
