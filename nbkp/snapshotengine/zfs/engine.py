"""
ZFS snapshots: snapshots of the dataset mounted at ``staging/``.

ZFS shows a dataset's snapshots in a hidden directory of it, ``.zfs/snapshot/``, and
nowhere else. So ``snapshots/`` is a symlink to that directory, and everything that
reads snapshots finds them where the other engines put theirs.
"""

import posixpath
from datetime import datetime

from nbkp.config import Config, SyncConfig, Volume
from nbkp.fsprotocol import STAGING_DIR
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.snapshotengine.common import (
    create_snapshot_timestamp,
    destination_volume,
    resolve_dest_path,
    snapshots_dir,
)
from nbkp.snapshotengine.description import EngineDescription
from nbkp.snapshotengine.errors import SnapshotOp, run_checked
from nbkp.snapshotengine.zfs.bounded import bounded_args


def create_snapshot(
    sync: SyncConfig,
    config: Config,
    *,
    now: datetime,
    platform: str,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner = run_on_volume,
) -> str:
    """
    Snapshot the dataset at ``staging/``, and return the path the snapshot appears at.

    *now* names the snapshot and *platform* (``sys.platform``) decides the macOS-safe
    name form; both come from the caller.
    """
    dst_vol = destination_volume(sync, config)
    snapshot = create_snapshot_timestamp(now, dst_vol, platform)
    snapshot_path = f"{snapshots_dir(sync, config)}/{snapshot.name}"
    dataset = _dataset_at(
        f"{resolve_dest_path(sync, config)}/{STAGING_DIR}",
        SnapshotOp.CREATE,
        snapshot_path,
        dst_vol,
        resolved_endpoints,
        run=run,
    )
    run_checked(
        SnapshotOp.CREATE,
        snapshot_path,
        bounded_args(build_create_snapshot_args(dataset, snapshot.name)),
        dst_vol,
        resolved_endpoints,
        run=run,
    )
    return snapshot_path


def delete_snapshot(
    path: str,
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> None:
    """
    Destroy the snapshot that appears at *path*, ``<destination>/snapshots/<name>``.

    ZFS unmounts it first when something read it lately, and refuses to destroy one that
    is in use.
    """
    snapshots, name = posixpath.split(path)
    dataset = _dataset_at(
        f"{posixpath.dirname(snapshots)}/{STAGING_DIR}",
        SnapshotOp.DELETE,
        path,
        volume,
        resolved_endpoints,
        run=run,
    )
    run_checked(
        SnapshotOp.DELETE,
        path,
        bounded_args(build_delete_snapshot_args(dataset, name)),
        volume,
        resolved_endpoints,
        run=run,
    )


def build_dataset_name_args(staging_path: str) -> list[str]:
    """
    Return the command that prints the name of the dataset holding *staging_path*.

    When no dataset is mounted there, it names the one of the directory above, so
    preflight first checks that ``staging/`` is the root of its dataset.
    """
    return ["zfs", "list", "-H", "-o", "name", staging_path]


def build_create_snapshot_args(dataset: str, name: str) -> list[str]:
    """Return the command snapshotting *dataset* as *name*."""
    return ["zfs", "snapshot", f"{dataset}@{name}"]


def build_delete_snapshot_args(dataset: str, name: str) -> list[str]:
    """
    Return the command destroying the snapshot *name* of *dataset*.

    The ``@`` keeps it to a snapshot: without one, ``zfs destroy`` takes the dataset.
    """
    return ["zfs", "destroy", f"{dataset}@{name}"]


def _dataset_at(
    staging_path: str,
    op: SnapshotOp,
    snapshot_path: str,
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> str:
    """Return the dataset at *staging_path*; a failure is one of *op*."""
    return run_checked(
        op,
        snapshot_path,
        bounded_args(build_dataset_name_args(staging_path)),
        volume,
        resolved_endpoints,
        run=run,
    ).stdout.strip()


DESCRIPTION = EngineDescription(
    create_snapshot=create_snapshot,
    delete_snapshot=delete_snapshot,
    programs=("zfs", "stat", "readlink", "ls", "ln"),
    script_summary=("ZFS: snapshot creation, latest symlink, pruning"),
)
