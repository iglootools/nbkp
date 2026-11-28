"""Fake sync result builders for manual testing."""

from nbkp.config import Config
from nbkp.fsprotocol import SNAPSHOTS_DIR
from nbkp.snapshots.errors import SnapshotOp
from nbkp.sync.results import (
    SyncFailureKind,
    SyncOutcome,
    SyncResult,
    SyncWarning,
    SyncWarningKind,
)


def snapshots_path(config: Config, sync_slug: str) -> str:
    """Return the ``snapshots/`` directory of *sync_slug*'s destination."""
    sync = config.syncs[sync_slug]
    dst_ep = config.destination_endpoint(sync)
    vol = config.volumes[dst_ep.volume]
    base = vol.path
    if dst_ep.subdir:
        base = f"{base}/{dst_ep.subdir}"
    return f"{base}/{SNAPSHOTS_DIR}"


def run_results(config: Config) -> list[SyncResult]:
    """Sync results: success, success+snapshot (local & remote), failure."""
    local_snap_base = snapshots_path(config, "photos-to-usb")
    local_snap = f"{local_snap_base}/2026-02-19T10-30-00.000Z"
    _docs_src = config.source_endpoint(config.syncs["docs-to-nas"])
    src_vol = config.volumes[_docs_src.volume]
    src_subdir = _docs_src.subdir
    return [
        SyncResult(
            sync_slug="music-to-usb",
            outcome=SyncOutcome.SUCCESS,
            dry_run=False,
            rsync_exit_code=0,
            output="",
        ),
        SyncResult(
            sync_slug="photos-to-usb",
            outcome=SyncOutcome.SUCCESS,
            dry_run=False,
            rsync_exit_code=0,
            output="",
            snapshot_path=local_snap,
            pruned_paths=(
                f"{local_snap_base}/2026-02-01T08-00-00.000Z",
                f"{local_snap_base}/2026-02-10T12-00-00.000Z",
            ),
            warnings=(
                SyncWarning(
                    kind=SyncWarningKind.ORPHAN_CLEANUP,
                    op=SnapshotOp.DELETE,
                    path=f"{local_snap_base}/2026-02-18T10-30-00.000Z",
                    stderr="Permission denied",
                ),
            ),
        ),
        SyncResult(
            sync_slug="docs-to-nas",
            outcome=SyncOutcome.FAILED,
            dry_run=False,
            rsync_exit_code=23,
            output=(
                "rsync: [sender] link_stat"
                f' "{src_vol.path}/{src_subdir}" failed:'
                " No such file or directory (2)\n"
                "rsync error: some files/attrs"
                " were not transferred (code 23)\n"
            ),
            failure=SyncFailureKind.RSYNC,
            detail="rsync exited with code 23",
        ),
    ]


def dry_run_results(config: Config) -> list[SyncResult]:
    """Return the sync results of :func:`run_results`, marked as a dry run."""
    return [r.model_copy(update={"dry_run": True}) for r in run_results(config)]
