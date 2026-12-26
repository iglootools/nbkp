"""Hard-link snapshots: directories that rsync fills using ``--link-dest``."""

from datetime import datetime

from nbkp.config import Config, SyncConfig
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.snapshotengine.common import (
    create_snapshot_timestamp,
    destination_volume,
    snapshots_dir,
)
from nbkp.snapshotengine.description import EngineDescription
from nbkp.snapshotengine.directories import (
    build_mkdir_snapshot_args,
    delete_snapshot,
)
from nbkp.snapshotengine.errors import SnapshotOp, run_checked


def create_snapshot_dir(
    sync: SyncConfig,
    config: Config,
    *,
    now: datetime,
    platform: str,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner = run_on_volume,
) -> str:
    """
    Create the snapshot directory, returning its full path.

    *now* names the snapshot and *platform* (``sys.platform``) decides the macOS-safe
    name form; both come from the caller.

    The snapshot directory must not exist yet: reusing one (two runs that
    get the same name) would have rsync write into a complete snapshot,
    possibly the one ``latest`` points to, and a failed rsync would then
    delete it.  Only ``snapshots/`` itself is created when missing.
    """
    resolved = resolved_endpoints
    dst_vol = destination_volume(sync, config)
    snapshot_path = snapshot_path_for(sync, config, now=now, platform=platform)
    parent = snapshots_dir(sync, config)
    run_checked(
        SnapshotOp.MKDIR,
        parent,
        ["mkdir", "-p", parent],
        dst_vol,
        resolved,
        run=run,
    )
    run_checked(
        SnapshotOp.MKDIR,
        snapshot_path,
        build_mkdir_snapshot_args(snapshot_path),
        dst_vol,
        resolved,
        run=run,
    )
    return snapshot_path


def snapshot_path_for(
    sync: SyncConfig,
    config: Config,
    *,
    now: datetime,
    platform: str,
) -> str:
    """
    Return the path :func:`create_snapshot_dir` would create, without creating it.

    Used by dry runs, which must not modify the destination.
    """
    dst_vol = destination_volume(sync, config)
    snapshot = create_snapshot_timestamp(now, dst_vol, platform)
    return f"{snapshots_dir(sync, config)}/{snapshot.name}"


DESCRIPTION = EngineDescription(
    create_snapshot=None,
    delete_snapshot=delete_snapshot,
    programs=("stat", "readlink", "ls", "ln", "mkdir", "rm"),
    script_summary=(
        "Hard-link: incremental backups via --link-dest, orphan cleanup, latest"
        " symlink, pruning, removal of the new snapshot after a failed rsync"
    ),
)
