"""
Classify snapshot candidates for ``snapshots show`` and ``prune``.

Also what their results mean for the command's outcome.
"""

from collections.abc import Sequence

from nbkp.backup.snapshots_models import (
    PruneResult,
    ShowResult,
    SnapshotErrorKind,
    SnapshotResultError,
    SnapshotSkipReason,
)
from nbkp.config import SyncSlug
from nbkp.policy import Strictness
from nbkp.preflight import SyncStatus, is_fatal


def _preflight_error(
    kind: SnapshotErrorKind,
    status: SyncStatus,
) -> SnapshotResultError:
    return SnapshotResultError(kind=kind, preflight_errors=tuple(status.errors))


def preflight_disposition(
    status: SyncStatus,
    strictness: Strictness,
) -> tuple[SnapshotSkipReason | None, SnapshotResultError | None]:
    """
    Decide from preflight whether a sync is processed, skipped or failed.

    Returns ``(skip_reason, error)``; ``(None, None)`` means "process it".
    A sync is a failure when it would abort ``run`` under *strictness*, and
    skipped otherwise. Only an expected-inactive sync (a disabled one included)
    can be non-fatal, so a sync with infrastructure errors is always a failure:
    these commands never read or delete snapshots on a destination preflight
    could not vouch for.
    """
    if status.active:
        return (None, None)
    elif not is_fatal(status, strictness):
        return (SnapshotSkipReason.INACTIVE, None)
    elif status.is_expected_inactive():
        return (None, _preflight_error(SnapshotErrorKind.INACTIVE, status))
    else:
        return (None, _preflight_error(SnapshotErrorKind.PREFLIGHT_ERRORS, status))


def has_errors(results: Sequence[ShowResult | PruneResult]) -> bool:
    """Whether ``snapshots show`` / ``prune`` exits non-zero."""
    return any(r.error is not None for r in results)


def failed_in_preflight(
    results: Sequence[ShowResult | PruneResult],
    sync_statuses: dict[SyncSlug, SyncStatus],
) -> bool:
    """
    Whether a sync errored because preflight found it inactive or broken.

    Those are the errors ``preflight troubleshoot`` explains; a snapshot
    operation failing on an active sync is not.
    """
    return any(
        r.error is not None and not sync_statuses[r.sync_slug].active for r in results
    )
