"""Fake ``snapshots prune`` result builders for manual testing."""

from nbkp.backup.snapshots_models import (
    PruneResult,
    SnapshotErrorKind,
    SnapshotResultError,
)
from nbkp.config import Config, SyncSlug
from nbkp.snapshotengine.errors import SnapshotOp
from nbkp.sync.testkit.results import snapshots_path


def prune_results(config: Config) -> list[PruneResult]:
    """Prune results: success, noop, error."""
    snap_base = snapshots_path(config, SyncSlug("photos-to-usb"))
    docs_base = snapshots_path(config, SyncSlug("docs-to-nas"))
    return [
        PruneResult(
            sync_slug="photos-to-usb",
            deleted=(
                f"{snap_base}/2026-01-01T00-00-00.000Z",
                f"{snap_base}/2026-01-15T00-00-00.000Z",
                f"{snap_base}/2026-02-01T00-00-00.000Z",
            ),
            kept=7,
            dry_run=False,
        ),
        PruneResult(
            sync_slug="music-to-usb",
            deleted=(),
            kept=5,
            dry_run=False,
        ),
        PruneResult(
            sync_slug="docs-to-nas",
            deleted=(),
            kept=0,
            dry_run=False,
            error=SnapshotResultError(
                kind=SnapshotErrorKind.OPERATION_FAILED,
                operation=SnapshotOp.DELETE,
                path=f"{docs_base}/2026-01-01T00:00:00.000Z",
                message="Permission denied",
            ),
        ),
    ]


def prune_dry_run_results(
    config: Config,
) -> list[PruneResult]:
    """Return a dry-run prune result that would delete two snapshots."""
    snap_base = snapshots_path(config, SyncSlug("photos-to-usb"))
    return [
        PruneResult(
            sync_slug="photos-to-usb",
            deleted=(
                f"{snap_base}/2026-01-01T00-00-00.000Z",
                f"{snap_base}/2026-01-15T00-00-00.000Z",
            ),
            kept=10,
            dry_run=True,
        ),
    ]
