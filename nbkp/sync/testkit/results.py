"""Fake sync result builders for manual testing."""

from nbkp.config import Config, SyncEndpointSlug, SyncSlug
from nbkp.snapshotengine.common import snapshots_dir
from nbkp.snapshotengine.errors import SnapshotOp
from nbkp.sync.results import (
    SyncFailureKind,
    SyncOutcome,
    SyncResult,
    SyncWarning,
    SyncWarningKind,
)


def snapshots_path(config: Config, sync_slug: SyncSlug) -> str:
    """Return the ``snapshots/`` directory of *sync_slug*'s destination."""
    sync = config.syncs[sync_slug]
    return snapshots_dir(sync, config)


def run_results(config: Config) -> list[SyncResult]:
    """Sync results: success, success+snapshot (local & remote), failure."""
    local_snap_base = snapshots_path(config, SyncSlug("photos-to-usb"))
    local_snap = f"{local_snap_base}/2026-02-19T10-30-00.000Z"
    _docs_src = config.sync_endpoints[SyncEndpointSlug("laptop-docs")]
    src_vol = config.volumes[_docs_src.volume]
    src_subdir = _docs_src.subdir
    return [
        SyncResult(
            sync_slug=SyncSlug("music-to-usb"),
            outcome=SyncOutcome.SUCCESS,
            dry_run=False,
            exit_code=0,
            output="",
        ),
        SyncResult(
            sync_slug=SyncSlug("photos-to-usb"),
            outcome=SyncOutcome.SUCCESS,
            dry_run=False,
            exit_code=0,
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
            sync_slug=SyncSlug("docs-to-nas"),
            outcome=SyncOutcome.FAILED,
            dry_run=False,
            exit_code=23,
            output=(
                "rsync: [sender] link_stat"
                f' "{src_vol.path}/{src_subdir}" failed:'
                " No such file or directory (2)\n"
                "rsync error: some files/attrs"
                " were not transferred (code 23)\n"
            ),
            failure=SyncFailureKind.RSYNC,
        ),
    ]


def dry_run_results(config: Config) -> list[SyncResult]:
    """Return the sync results of :func:`run_results`, marked as a dry run."""
    return [r.model_copy(update={"dry_run": True}) for r in run_results(config)]
