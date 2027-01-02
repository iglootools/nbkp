"""
Apply the strictness policy to preflight sync statuses.

The :class:`~nbkp.policy.Strictness` enum is generic run policy and lives in
:mod:`nbkp.policy`; this module owns the preflight-status-aware
:func:`is_fatal` and :func:`aborts_run` predicates and :func:`has_fatal_errors`.
"""

from nbkp.config import SyncSlug
from nbkp.policy import Severity, Strictness
from nbkp.preflight.status.sync import SyncErrorKind, SyncStatus


def _is_disabled(status: SyncStatus) -> bool:
    """Return whether a sync is disabled: never attempted, never fatal."""
    return SyncErrorKind.DISABLED in status.errors


def is_fatal(status: SyncStatus, strictness: Strictness) -> bool:
    """
    Whether *status* makes a run or a check fail under *strictness*.

    See :class:`Strictness` for the two modes.  Disabled syncs are never
    fatal, under any mode: the runner never attempts them, so they cannot
    make a run fail (``enabled: false`` is a choice, not a problem).
    """
    match (status.active or _is_disabled(status), strictness):
        case (True, _):
            return False
        case (False, Strictness.IGNORE_NONE):
            return True
        case (False, Strictness.IGNORE_INACTIVE):
            return not status.is_expected_inactive()


def severity_of_sync(status: SyncStatus, strictness: Strictness) -> Severity:
    """
    Return how bad *status* is for a run or a check under *strictness*.

    The errors of the sync alone do not tell: for a problem of its source or its
    destination, they only say that this end is inactive.
    """
    if status.active:
        return Severity.OK
    return Severity.ERROR if is_fatal(status, strictness) else Severity.WARNING


def aborts_run(status: SyncStatus, strictness: Strictness) -> bool:
    """
    Whether *status* keeps every sync of the run from starting under *strictness*.

    A fatal sync does, unless all it lacks is the tool it runs or a credential: that
    says nothing about the other syncs, so they run, and the run still fails at the end.
    Under ``IGNORE_NONE`` it aborts the run like any other error.
    """
    return is_fatal(status, strictness) and not (
        strictness is Strictness.IGNORE_INACTIVE
        and status.is_blocked_by_its_own_needs()
    )


def has_fatal_errors(
    sync_statuses: dict[SyncSlug, SyncStatus],
    *,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
) -> bool:
    """Return True if any sync has errors that make a run or a check fail."""
    return any(is_fatal(s, strictness) for s in sync_statuses.values())
