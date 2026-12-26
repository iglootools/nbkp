"""
Reflink snapshots: copies of ``staging/`` whose files share their blocks with it.

On a filesystem that supports it, ``cp`` can clone a file: the clone has its own inode
but takes no space until either one changes. Unlike a btrfs snapshot, cloning a tree is
not one step, so an interrupted copy leaves a partial directory, as an interrupted
hard-link sync does.
"""

from datetime import datetime

from nbkp.config import Config, SyncConfig, Volume
from nbkp.fsprotocol import STAGING_DIR
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.snapshotengine.common import (
    create_snapshot_timestamp,
    destination_volume,
    is_macos_local,
    resolve_dest_path,
    snapshots_dir,
)
from nbkp.snapshotengine.description import EngineDescription
from nbkp.snapshotengine.directories import build_mkdir_snapshot_args, delete_snapshot
from nbkp.snapshotengine.errors import SnapshotOp, SnapshotOperationError, run_checked

_MAX_ERROR_LINES = 5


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
    Clone ``staging/`` into a new directory of ``snapshots/``, and return its path.

    *now* names the snapshot and *platform* (``sys.platform``) decides the macOS-safe
    name form and which ``cp`` runs; both come from the caller.

    The directory is made first, with a plain ``mkdir``, so that a name collision fails
    rather than have ``cp`` add to an existing snapshot. When the copy fails, the
    partial directory is removed; the error says when it could not be, and the next
    run's orphan cleanup then removes it.
    """
    dst_vol = destination_volume(sync, config)
    snapshot = create_snapshot_timestamp(now, dst_vol, platform)
    snapshot_path = f"{snapshots_dir(sync, config)}/{snapshot.name}"
    staging_path = f"{resolve_dest_path(sync, config)}/{STAGING_DIR}"
    run_checked(
        SnapshotOp.MKDIR,
        snapshot_path,
        build_mkdir_snapshot_args(snapshot_path),
        dst_vol,
        resolved_endpoints,
        run=run,
    )
    try:
        run_checked(
            SnapshotOp.CREATE,
            snapshot_path,
            build_create_snapshot_args(
                staging_path,
                snapshot_path,
                macos=is_macos_local(dst_vol, platform),
            ),
            dst_vol,
            resolved_endpoints,
            run=run,
        )
    except SnapshotOperationError as e:
        removal_failure = _removal_failure(
            snapshot_path,
            dst_vol,
            resolved_endpoints,
            run,
        )
        note = _first_lines(e.stderr) + (
            f"; removing the partial snapshot also failed: {removal_failure}"
            if removal_failure is not None
            else ""
        )
        raise SnapshotOperationError(
            SnapshotOp.CREATE,
            snapshot_path,
            note,
        ) from e
    return snapshot_path


def build_create_snapshot_args(
    staging_path: str,
    snapshot_path: str,
    *,
    macos: bool,
) -> list[str]:
    """
    Return the command cloning what *staging_path* holds into *snapshot_path*.

    GNU ``cp --reflink=always`` fails rather than copy the data. macOS's ``cp -c``
    copies it when it cannot clone, so preflight refuses a volume that is not APFS. It
    is called by its path because a GNU ``cp``, which has no ``-c``, often comes first
    in the ``PATH`` of a Mac.
    """
    copy = ["/bin/cp", "-cpR"] if macos else ["cp", "-a", "--reflink=always"]
    return [*copy, f"{staging_path}/.", f"{snapshot_path}/"]


def _first_lines(stderr: str) -> str:
    """Return the start of *stderr*: ``cp`` repeats a refusal for each file."""
    lines = stderr.strip().splitlines()
    kept = lines[:_MAX_ERROR_LINES]
    omitted = len(lines) - len(kept)
    return "\n".join([*kept, *([f"({omitted} more lines)"] if omitted else [])])


def _removal_failure(
    snapshot_path: str,
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> str | None:
    """Remove a partial snapshot; why that failed, or ``None``."""
    try:
        delete_snapshot(snapshot_path, volume, resolved_endpoints, run=run)
    except SnapshotOperationError as e:
        return e.stderr.strip()
    else:
        return None


DESCRIPTION = EngineDescription(
    create_snapshot=create_snapshot,
    delete_snapshot=delete_snapshot,
    programs=("stat", "readlink", "ls", "ln", "mkdir", "rm", "cp"),
    script_summary=(
        "Reflink: snapshot creation, orphan cleanup, latest symlink, pruning, removal"
        " of the new snapshot after a failed copy"
    ),
)
