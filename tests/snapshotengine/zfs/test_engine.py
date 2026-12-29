"""Tests for nbkp.snapshotengine.zfs.engine: snapshots of the staging/ dataset."""

from datetime import UTC, datetime

import pytest

from nbkp.config import LocalVolume, SnapshotsConfig
from nbkp.snapshotengine.errors import SnapshotOp, SnapshotOperationError
from nbkp.snapshotengine.zfs.bounded import bounded_args
from nbkp.snapshotengine.zfs.engine import create_snapshot, delete_snapshot
from tests.fakes import FakeCommandRunner, completed
from tests.fixtures.config import two_volume_config

_NOW = datetime(2026, 2, 21, 12, 0, 0, tzinfo=UTC)
_VOLUME = LocalVolume(slug="dst", path="/dst")
_NAME = "2026-02-21T12:00:00.000Z"
_PATH = f"/dst/snapshots/{_NAME}"
_LIST = bounded_args(["zfs", "list", "-H", "-o", "name", "/dst/staging"])
_LIST_FROM_SNAPSHOTS = bounded_args(
    ["zfs", "list", "-H", "-o", "name", "/dst/snapshots/../.."],
)


def _create(run: FakeCommandRunner) -> str:
    sync, config = two_volume_config(
        dst=_VOLUME,
        dst_snapshots=SnapshotsConfig(engine="zfs"),
    )
    return create_snapshot(
        sync,
        config,
        now=_NOW,
        platform="linux",
        resolved_endpoints={},
        run=run,
    )


def _on_tank() -> FakeCommandRunner:
    dataset = completed(stdout="tank/photos/staging\n")
    return (
        FakeCommandRunner()
        .on(*_LIST, returns=dataset)
        .on(*_LIST_FROM_SNAPSHOTS, returns=dataset)
    )


def test_create_snapshots_the_dataset_of_staging() -> None:
    run = _on_tank()
    assert _create(run) == _PATH
    assert run.commands == [
        _LIST,
        bounded_args(["zfs", "snapshot", f"tank/photos/staging@{_NAME}"]),
    ]


def test_delete_destroys_the_snapshot_and_nothing_else() -> None:
    run = _on_tank()
    delete_snapshot(_PATH, _VOLUME, {}, run=run)
    assert run.commands == [
        _LIST_FROM_SNAPSHOTS,
        bounded_args(["zfs", "destroy", f"tank/photos/staging@{_NAME}"]),
    ]


def test_without_a_dataset_nothing_is_destroyed() -> None:
    run = FakeCommandRunner().on(
        *_LIST_FROM_SNAPSHOTS,
        returns=completed(returncode=1, stderr="not a ZFS filesystem"),
    )
    with pytest.raises(SnapshotOperationError, match="not a ZFS filesystem") as caught:
        delete_snapshot(_PATH, _VOLUME, {}, run=run)
    assert (caught.value.op, caught.value.path) == (SnapshotOp.DELETE, _PATH)
    assert run.commands == [_LIST_FROM_SNAPSHOTS]
