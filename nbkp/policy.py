"""
Run policy: how strict to be about findings, and how bad each one is.

Decision logic shared by preflight, the mount lifecycle and the sync runner.
Each domain owns the predicate "is this finding an expected, inactive state?"
(preflight uses its ``INACTIVE_*_ERRORS`` frozensets, the mount lifecycle a
small set of failure reasons, the sync runner the ``SKIPPED`` / ``CANCELLED``
outcomes); turning that predicate into a :class:`Severity` under the active
:class:`Strictness` happens once, in :func:`classify_severity`.

How a severity is *shown* (symbols, colors) is presentation, left to the
CLI layer (``severity_symbol`` / ``severity_style``).
"""

import enum


class Strictness(enum.StrEnum):
    """
    Controls how preflight errors affect the run and its exit code.

    - ``IGNORE_INACTIVE`` (the default): expected-inactive errors (missing
      sentinels, unreachable hosts) skip the sync; infrastructure errors abort the
      run, except a missing engine tool, which skips the syncs that use it and fails
      the run at the end. For sources and destinations that come and go, where a drive
      that is not plugged in is the normal state, not a problem.
    - ``IGNORE_NONE``: every error aborts the run, an inactive sync included. For
      a scheduled run that expects every drive to be there, so that one missing is
      reported rather than skipped.

    No mode runs a sync with infrastructure errors: a wrong check is a bug to
    fix, and running anyway would write to a destination preflight could not
    vouch for.
    """

    IGNORE_NONE = enum.auto()
    IGNORE_INACTIVE = enum.auto()


class Severity(enum.StrEnum):
    """
    Three-way classification of a finding.

    ``OK``; ``WARNING`` (non-fatal under the current policy); ``ERROR``
    (fatal).
    """

    OK = enum.auto()
    WARNING = enum.auto()
    ERROR = enum.auto()


def classify_severity(*, is_inactive: bool, strictness: Strictness) -> Severity:
    """
    Apply the strictness policy to an "is this inactive?" boolean.

    Each domain owns the predicate, but the strictness match-case lives
    here so the policy change point isn't scattered across modules.
    """
    match strictness:
        case Strictness.IGNORE_NONE:
            return Severity.ERROR
        case Strictness.IGNORE_INACTIVE:
            return Severity.WARNING if is_inactive else Severity.ERROR
