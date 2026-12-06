"""Tests for nbkp.sync.plan: the steps a run takes for a sync."""

from nbkp.config import BtrfsSnapshotConfig, HardLinkSnapshotConfig
from nbkp.fsprotocol import Snapshot
from nbkp.sync.plan import SyncStepKind, plan_sync
from tests.fixtures.config import two_volume_config
from tests.fixtures.preflight import local_vol_statuses, sync_status


class TestPlanSync:
    def test_a_plain_sync_only_runs_rsync(self) -> None:
        _, config = two_volume_config()
        status = sync_status(config, local_vol_statuses(config), "s1")

        plan = plan_sync(status, config, {})

        assert [step.kind for step in plan.steps] == [SyncStepKind.RSYNC]
        assert plan.rsync_args[-1] == "/mnt/dst/"

    def test_a_btrfs_sync_snapshots_staging_then_moves_latest(self) -> None:
        _, config = two_volume_config(
            dst_btrfs=BtrfsSnapshotConfig(enabled=True, max_snapshots=3),
        )
        status = sync_status(config, local_vol_statuses(config), "s1")

        plan = plan_sync(status, config, {})

        assert [step.kind for step in plan.steps] == [
            SyncStepKind.RSYNC,
            SyncStepKind.CREATE_SNAPSHOT,
            SyncStepKind.UPDATE_LATEST,
        ]
        assert plan.rsync_args[-1] == "/mnt/dst/staging/"
        assert plan.max_snapshots == 3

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

        plan = plan_sync(status, config, {})

        assert [step.kind for step in plan.steps] == [
            SyncStepKind.MKDIR_SNAPSHOT,
            SyncStepKind.RSYNC,
            SyncStepKind.UPDATE_LATEST,
        ]
        assert f"--link-dest=../{latest.name}" in plan.rsync_args
