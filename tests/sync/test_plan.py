"""Tests for nbkp.sync.plan: the steps a run takes for a sync."""

from nbkp.config import BtrfsSnapshotConfig, HardLinkSnapshotConfig
from nbkp.fsprotocol import Snapshot
from nbkp.sync.plan import SyncStepKind, TransferTarget, plan_sync
from tests.fixtures.config import two_volume_config
from tests.fixtures.preflight import local_vol_statuses, sync_status


class TestPlanSync:
    def test_a_plain_sync_only_runs_rsync(self) -> None:
        _, config = two_volume_config()
        status = sync_status(config, local_vol_statuses(config), "s1")

        plan = plan_sync(status, config, {}, prune=True)

        assert [step.kind for step in plan.steps] == [SyncStepKind.TRANSFER]
        assert plan.steps[0].transfer_target is TransferTarget.DESTINATION
        assert plan.transfer_args[-1] == "/mnt/dst/"

    def test_a_btrfs_sync_snapshots_staging_moves_latest_then_prunes(self) -> None:
        _, config = two_volume_config(
            dst_btrfs=BtrfsSnapshotConfig(enabled=True, max_snapshots=3),
        )
        status = sync_status(config, local_vol_statuses(config), "s1")

        plan = plan_sync(status, config, {}, prune=True)

        assert [step.kind for step in plan.steps] == [
            SyncStepKind.TRANSFER,
            SyncStepKind.CREATE_SNAPSHOT,
            SyncStepKind.UPDATE_LATEST,
            SyncStepKind.PRUNE,
        ]
        assert plan.steps[0].transfer_target is TransferTarget.STAGING
        assert plan.transfer_args[-1] == "/mnt/dst/staging/"
        assert plan.max_snapshots == 3

    def test_a_sync_without_max_snapshots_is_not_pruned(self) -> None:
        _, config = two_volume_config(dst_btrfs=BtrfsSnapshotConfig(enabled=True))
        status = sync_status(config, local_vol_statuses(config), "s1")

        plan = plan_sync(status, config, {}, prune=True)

        assert SyncStepKind.PRUNE not in [step.kind for step in plan.steps]

    def test_no_prune_leaves_out_pruning(self) -> None:
        _, config = two_volume_config(
            dst_btrfs=BtrfsSnapshotConfig(enabled=True, max_snapshots=3),
        )
        status = sync_status(config, local_vol_statuses(config), "s1")

        plan = plan_sync(status, config, {}, prune=False)

        assert SyncStepKind.PRUNE not in [step.kind for step in plan.steps]

    def test_a_hard_link_sync_links_against_the_latest_snapshot(self) -> None:
        _, config = two_volume_config(
            dst_hard_link=HardLinkSnapshotConfig(enabled=True),
        )
        latest = Snapshot.from_name("2026-03-06T14:30:00.000Z")
        status = sync_status(
            config,
            local_vol_statuses(config),
            "s1",
            destination_latest_snapshot=latest,
        )

        plan = plan_sync(status, config, {}, prune=True)

        assert [step.kind for step in plan.steps] == [
            SyncStepKind.CLEANUP_ORPHANS,
            SyncStepKind.MKDIR_SNAPSHOT,
            SyncStepKind.TRANSFER,
            SyncStepKind.UPDATE_LATEST,
        ]
        rsync = plan.steps[2]
        assert rsync.transfer_target is TransferTarget.NEW_SNAPSHOT
        assert rsync.link_dest == f"../{latest.name}"
        assert f"--link-dest=../{latest.name}" in plan.transfer_args
        assert plan.latest == latest

    def test_the_snapshot_steps_are_those_with_a_snapshot_command(self) -> None:
        _, config = two_volume_config(
            dst_hard_link=HardLinkSnapshotConfig(enabled=True, max_snapshots=2),
        )
        status = sync_status(config, local_vol_statuses(config), "s1")

        plan = plan_sync(status, config, {}, prune=True)

        assert [step.kind for step in plan.snapshot_steps] == [
            SyncStepKind.MKDIR_SNAPSHOT,
            SyncStepKind.UPDATE_LATEST,
        ]
