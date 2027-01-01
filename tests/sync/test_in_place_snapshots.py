"""Tests for the syncs that take in-place snapshots: their steps, and their run."""

from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RetentionConfig,
    RsyncSyncConfig,
    SyncEndpoint,
    SyncSlug,
    VolumeInPlaceSnapshotsConfig,
)
from nbkp.config.protocol import InPlaceSnapshotEngine
from nbkp.sync import SyncOutcome
from nbkp.sync.plan import SyncPlan, SyncStepKind, TransferTarget, plan_sync
from tests.fakes import FakeCommandRunner, FakeRsync, completed
from tests.fixtures.preflight import local_vol_statuses, sync_status
from tests.sync.runner_helpers import run_syncs

_TAKES = SyncSlug("snapshot-photos")
_READS = SyncSlug("backup")
_LAYOUT = "/drive/.nbkp-snapshots"


def _config(
    engine: InPlaceSnapshotEngine,
    subdir: str | None = "photos",
    drive: str = "/drive",
) -> Config:
    return Config(
        volumes={
            "drive": LocalVolume(
                slug="drive",
                path=drive,
                in_place_snapshots=VolumeInPlaceSnapshotsConfig(
                    engine=engine,
                    retention_rules=RetentionConfig(last=3),
                ),
            ),
            "dst": LocalVolume(slug="dst", path="/dst"),
        },
        sync_endpoints={
            "photos": SyncEndpoint(slug="photos", volume="drive", subdir=subdir),
            "copy": SyncEndpoint(slug="copy", volume="dst"),
        },
        syncs={
            _READS: RsyncSyncConfig(slug=_READS, source="photos", destination="copy"),
        },
    ).with_in_place_snapshots()


def _plan(config: Config, slug: SyncSlug, platform: str = "linux") -> SyncPlan:
    status = sync_status(config, local_vol_statuses(config), slug)
    return plan_sync(status, config, {}, prune=True, platform=platform)


@pytest.mark.parametrize(
    ("engine", "before", "after"),
    [
        ("btrfs", [], []),
        ("zfs", [], []),
        ("reflink", [SyncStepKind.CLEANUP_ORPHANS], [SyncStepKind.FLUSH]),
    ],
)
def test_only_a_snapshot_is_taken(
    engine: InPlaceSnapshotEngine,
    before: list[SyncStepKind],
    after: list[SyncStepKind],
) -> None:
    plan = _plan(_config(engine), _TAKES)
    assert [step.kind for step in plan.steps] == [
        *before,
        SyncStepKind.CREATE_SNAPSHOT,
        *after,
        SyncStepKind.UPDATE_LATEST,
        SyncStepKind.PRUNE,
    ]
    assert plan.transfer_args == ()
    assert plan.retention_rules == RetentionConfig(last=3)


def _snapshot_args(plan: SyncPlan) -> tuple[str, ...]:
    [args] = [s.args for s in plan.steps if s.kind is SyncStepKind.CREATE_SNAPSHOT]
    return args


def test_btrfs_snapshots_the_source_itself() -> None:
    args = _snapshot_args(_plan(_config("btrfs"), _TAKES))
    assert args[-2:] == ("/drive/photos", f"{_LAYOUT}/photos/snapshots/<timestamp>")


def test_a_clone_starts_from_the_source_itself() -> None:
    args = _snapshot_args(_plan(_config("reflink"), _TAKES))
    assert args[-2:] == (
        "/drive/photos/.",
        f"{_LAYOUT}/photos/snapshots/<timestamp>/",
    )


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_a_clone_of_a_volume_leaves_out_its_own_snapshots(platform: str) -> None:
    args = _snapshot_args(_plan(_config("reflink", None), _TAKES, platform))
    assert args[:2] == ("find", "/drive/.")
    left_out = {args[i + 1] for i, arg in enumerate(args) if arg == "-name"}
    assert {".nbkp-snapshots", ".Trashes", "lost+found"} <= left_out


def test_the_backup_reads_the_snapshot() -> None:
    plan = _plan(_config("reflink"), _READS)
    assert plan.steps[0].transfer_target is TransferTarget.DESTINATION
    assert plan.transfer_args[-2:] == (f"{_LAYOUT}/photos/latest/", "/dst/")


def _run_with_snapshot_command(
    returncode: int,
    drive: Path,
) -> list[tuple[str, SyncOutcome]]:
    # nbkp writes the latest link of a local volume itself.
    (drive / ".nbkp-snapshots/photos").mkdir(parents=True)
    config = _config("btrfs", drive=str(drive))
    volumes = local_vol_statuses(config)
    statuses = {slug: sync_status(config, volumes, slug) for slug in config.syncs}
    run = FakeCommandRunner()
    run.on("btrfs", "subvolume", "snapshot", returns=completed(returncode))
    results = run_syncs(
        config,
        statuses,
        run_command=run,
        rsync=FakeRsync(),
        prune=False,
    )
    return [(r.sync_slug, r.outcome) for r in results]


def test_the_snapshot_comes_before_the_backup(tmp_path: Path) -> None:
    assert _run_with_snapshot_command(0, tmp_path) == [
        (_TAKES, SyncOutcome.SUCCESS),
        (_READS, SyncOutcome.SUCCESS),
    ]


def test_without_its_snapshot_the_backup_does_not_run(tmp_path: Path) -> None:
    assert _run_with_snapshot_command(1, tmp_path) == [
        (_TAKES, SyncOutcome.FAILED),
        (_READS, SyncOutcome.CANCELLED),
    ]
