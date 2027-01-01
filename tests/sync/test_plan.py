"""Tests for nbkp.sync.plan: the steps a run takes for a sync."""

import pytest

from nbkp.config import RetentionConfig, SnapshotsConfig, SyncSlug
from nbkp.fsprotocol import Snapshot
from nbkp.preflight import ZfsDiagnostics
from nbkp.sync.plan import SyncStepKind, TransferTarget, plan_sync
from tests.fixtures.config import two_volume_config
from tests.fixtures.preflight import local_vol_statuses, sync_status


class TestPlanSync:
    def test_a_plain_sync_runs_rsync_then_flushes(self) -> None:
        _, config = two_volume_config()
        status = sync_status(config, local_vol_statuses(config), SyncSlug("s1"))

        plan = plan_sync(status, config, {}, prune=True, platform="linux")

        assert [step.kind for step in plan.steps] == [
            SyncStepKind.TRANSFER,
            SyncStepKind.FLUSH,
        ]
        assert plan.steps[0].transfer_target is TransferTarget.DESTINATION
        assert plan.steps[1].args == ("sync", "-f", "/mnt/dst/.nbkp-dst")
        assert plan.transfer_args[-1] == "/mnt/dst/"

    def test_a_btrfs_sync_snapshots_staging_moves_latest_then_prunes(self) -> None:
        _, config = two_volume_config(
            dst_snapshots=SnapshotsConfig(
                engine="btrfs",
                retention_rules=RetentionConfig(last=3),
            ),
        )
        status = sync_status(config, local_vol_statuses(config), SyncSlug("s1"))

        plan = plan_sync(status, config, {}, prune=True, platform="linux")

        assert [step.kind for step in plan.steps] == [
            SyncStepKind.TRANSFER,
            SyncStepKind.CREATE_SNAPSHOT,
            SyncStepKind.UPDATE_LATEST,
            SyncStepKind.PRUNE,
        ]
        assert plan.steps[0].transfer_target is TransferTarget.STAGING
        assert plan.transfer_args[-1] == "/mnt/dst/staging/"
        assert plan.retention_rules == RetentionConfig(last=3)

    @pytest.mark.parametrize(
        ("platform", "copy"),
        [("linux", ("cp", "-a", "--reflink=always")), ("darwin", ("/bin/cp", "-cpR"))],
    )
    def test_a_reflink_sync_clones_staging(
        self,
        platform: str,
        copy: tuple[str, ...],
    ) -> None:
        _, config = two_volume_config(
            dst_snapshots=SnapshotsConfig(
                engine="reflink",
                retention_rules=RetentionConfig(last=3),
            ),
        )
        status = sync_status(config, local_vol_statuses(config), SyncSlug("s1"))

        plan = plan_sync(status, config, {}, prune=True, platform=platform)

        assert [step.kind for step in plan.steps] == [
            SyncStepKind.CLEANUP_ORPHANS,
            SyncStepKind.TRANSFER,
            SyncStepKind.CREATE_SNAPSHOT,
            SyncStepKind.FLUSH,
            SyncStepKind.UPDATE_LATEST,
            SyncStepKind.PRUNE,
        ]
        assert plan.steps[1].transfer_target is TransferTarget.STAGING
        assert plan.steps[2].args == (
            *copy,
            "/mnt/dst/staging/.",
            "/mnt/dst/snapshots/<timestamp>/",
        )

    @pytest.mark.parametrize(
        ("dataset", "planned"),
        [("tank/photos/staging", "tank/photos/staging"), (None, "<dataset>")],
    )
    def test_a_zfs_sync_snapshots_the_dataset(
        self,
        dataset: str | None,
        planned: str,
    ) -> None:
        _, config = two_volume_config(
            dst_snapshots=SnapshotsConfig(
                engine="zfs",
                retention_rules=RetentionConfig(last=3),
            ),
        )
        status = sync_status(config, local_vol_statuses(config), SyncSlug("s1"))
        destination = status.destination_endpoint_status
        assert destination is not None
        assert destination.diagnostics is not None
        diagnostics = destination.diagnostics.model_copy(
            update={"zfs": ZfsDiagnostics(dataset=dataset)},
        )
        status = status.model_copy(
            update={
                "destination_endpoint_status": destination.model_copy(
                    update={"diagnostics": diagnostics},
                ),
            },
        )

        plan = plan_sync(status, config, {}, prune=True, platform="linux")

        assert [step.kind for step in plan.steps] == [
            SyncStepKind.TRANSFER,
            SyncStepKind.CREATE_SNAPSHOT,
            SyncStepKind.UPDATE_LATEST,
            SyncStepKind.PRUNE,
        ]
        assert plan.steps[0].transfer_target is TransferTarget.STAGING
        assert plan.steps[1].args == ("zfs", "snapshot", f"{planned}@<timestamp>")

    def test_a_sync_without_keep_is_not_pruned(self) -> None:
        _, config = two_volume_config(dst_snapshots=SnapshotsConfig(engine="btrfs"))
        status = sync_status(config, local_vol_statuses(config), SyncSlug("s1"))

        plan = plan_sync(status, config, {}, prune=True, platform="linux")

        assert SyncStepKind.PRUNE not in [step.kind for step in plan.steps]

    def test_no_prune_leaves_out_pruning(self) -> None:
        _, config = two_volume_config(
            dst_snapshots=SnapshotsConfig(
                engine="btrfs",
                retention_rules=RetentionConfig(last=3),
            ),
        )
        status = sync_status(config, local_vol_statuses(config), SyncSlug("s1"))

        plan = plan_sync(status, config, {}, prune=False, platform="linux")

        assert SyncStepKind.PRUNE not in [step.kind for step in plan.steps]

    def test_a_hard_link_sync_links_against_the_latest_snapshot(self) -> None:
        _, config = two_volume_config(
            dst_snapshots=SnapshotsConfig(engine="hard-link"),
        )
        latest = Snapshot.from_name("2026-03-06T14:30:00.000Z")
        status = sync_status(
            config,
            local_vol_statuses(config),
            SyncSlug("s1"),
            destination_latest_snapshot=latest,
        )

        plan = plan_sync(status, config, {}, prune=True, platform="linux")

        assert [step.kind for step in plan.steps] == [
            SyncStepKind.CLEANUP_ORPHANS,
            SyncStepKind.MKDIR_SNAPSHOT,
            SyncStepKind.TRANSFER,
            SyncStepKind.FLUSH,
            SyncStepKind.UPDATE_LATEST,
        ]
        rsync = plan.steps[2]
        assert rsync.transfer_target is TransferTarget.NEW_SNAPSHOT
        assert rsync.link_dest == f"../{latest.name}"
        assert f"--link-dest=../{latest.name}" in plan.transfer_args
        assert plan.latest == latest

    def test_the_snapshot_steps_are_those_with_a_snapshot_command(self) -> None:
        _, config = two_volume_config(
            dst_snapshots=SnapshotsConfig(
                engine="hard-link",
                retention_rules=RetentionConfig(last=2),
            ),
        )
        status = sync_status(config, local_vol_statuses(config), SyncSlug("s1"))

        plan = plan_sync(status, config, {}, prune=True, platform="linux")

        assert [step.kind for step in plan.snapshot_steps] == [
            SyncStepKind.MKDIR_SNAPSHOT,
            SyncStepKind.UPDATE_LATEST,
        ]
