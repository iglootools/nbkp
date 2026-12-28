"""Tests for sync result → severity mapping (display icon and exit code)."""

import subprocess

import pytest

from nbkp.config import SyncSlug
from nbkp.policy import Severity, Strictness
from nbkp.preflight import SyncErrorKind
from nbkp.sync.results import (
    SyncFailureKind,
    SyncOutcome,
    SyncResult,
    result_severity,
)

_OK_PROC = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")


def _success() -> SyncResult:
    return SyncResult.succeeded(SyncSlug("s"), dry_run=False, proc=_OK_PROC)


def _failed() -> SyncResult:
    return SyncResult.failed(
        SyncSlug("s"),
        dry_run=False,
        failure=SyncFailureKind.RSYNC,
        transport_error="boom",
    )


def _skipped(kind: SyncFailureKind) -> SyncResult:
    return SyncResult.skipped(
        SyncSlug("s"),
        dry_run=False,
        failure=kind,
        preflight_errors=(SyncErrorKind.DISABLED,),
    )


def _cancelled(kind: SyncFailureKind) -> SyncResult:
    return SyncResult.cancelled(
        SyncSlug("s"),
        dry_run=False,
        failure=kind,
        upstream=SyncSlug("up"),
    )


ALL_STRICTNESS = list(Strictness)


class TestRuntimeOutcomes:
    @pytest.mark.parametrize("strictness", ALL_STRICTNESS)
    def test_success_is_ok(self, strictness: Strictness) -> None:
        assert result_severity(_success(), strictness) is Severity.OK

    @pytest.mark.parametrize("strictness", ALL_STRICTNESS)
    def test_failed_is_error(self, strictness: Strictness) -> None:
        """A runtime failure is an error regardless of strictness."""
        assert result_severity(_failed(), strictness) is Severity.ERROR

    @pytest.mark.parametrize("strictness", ALL_STRICTNESS)
    def test_cancelled_by_failed_upstream_is_error(
        self,
        strictness: Strictness,
    ) -> None:
        result = _cancelled(SyncFailureKind.UPSTREAM_FAILED)
        assert result_severity(result, strictness) is Severity.ERROR


class TestInactiveRootedOutcomes:
    """Skips and cancellations rooted in expected inactivity."""

    @pytest.mark.parametrize(
        "result",
        [
            _skipped(SyncFailureKind.INACTIVE),
            _skipped(SyncFailureKind.DRY_RUN_PENDING),
            _cancelled(SyncFailureKind.UPSTREAM_SKIPPED),
        ],
    )
    @pytest.mark.parametrize(
        ("strictness", "expected"),
        [
            (Strictness.IGNORE_INACTIVE, Severity.WARNING),
            (Strictness.IGNORE_NONE, Severity.ERROR),
        ],
    )
    def test_follow_inactive_policy(
        self,
        result: SyncResult,
        strictness: Strictness,
        expected: Severity,
    ) -> None:
        assert result_severity(result, strictness) is expected


class TestDisabledRootedOutcomes:
    """
    A disabled sync, and what it cancels, is never fatal.

    As the docs say: a disabled sync is never fatal, and a cancellation is as severe as
    its cause.
    """

    @pytest.mark.parametrize(
        "result",
        [
            _skipped(SyncFailureKind.DISABLED),
            _cancelled(SyncFailureKind.UPSTREAM_DISABLED),
        ],
    )
    @pytest.mark.parametrize("strictness", ALL_STRICTNESS)
    def test_never_an_error(self, result: SyncResult, strictness: Strictness) -> None:
        assert result_severity(result, strictness) is Severity.WARNING


class TestPreflightSkip:
    """Skipped for infrastructure errors: an error under every mode."""

    @pytest.mark.parametrize(
        ("strictness", "expected"),
        [
            (Strictness.IGNORE_INACTIVE, Severity.ERROR),
            (Strictness.IGNORE_NONE, Severity.ERROR),
        ],
    )
    def test_follows_infrastructure_policy(
        self,
        strictness: Strictness,
        expected: Severity,
    ) -> None:
        result = _skipped(SyncFailureKind.PREFLIGHT)
        assert result_severity(result, strictness) is expected


class TestSyncResultModel:
    def test_success_is_derived_from_outcome(self) -> None:
        assert _success().success is True
        assert _failed().success is False

    def test_json_keeps_success_field(self) -> None:
        dumped = _failed().model_dump(mode="json")
        assert dumped["success"] is False
        assert dumped["outcome"] == "failed"
        assert dumped["failure"] == "rsync"

    def test_inconsistent_outcome_rejected(self) -> None:
        with pytest.raises(ValueError, match="contradicts"):
            SyncResult(
                sync_slug=SyncSlug("s"),
                outcome=SyncOutcome.SUCCESS,
                dry_run=False,
                failure=SyncFailureKind.RSYNC,
            )

    def test_cancelled_by_required_for_cancellation(self) -> None:
        with pytest.raises(ValueError, match="cancelled_by"):
            SyncResult(
                sync_slug=SyncSlug("s"),
                outcome=SyncOutcome.CANCELLED,
                dry_run=False,
                failure=SyncFailureKind.UPSTREAM_FAILED,
            )

    def test_assignment_rejected(self) -> None:
        result = _success()
        with pytest.raises(ValueError, match="frozen"):
            result.transport_error = "x"  # ty: ignore[invalid-assignment] -- the write must be refused
