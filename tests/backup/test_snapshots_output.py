"""Tests for the human output of `snapshots show` / `snapshots prune`."""

from collections.abc import Callable, Sequence
from io import StringIO
from typing import Any

import pytest
from rich.console import Console, RenderableType

from nbkp.backup.output.snapshots import (
    format_human_prune_results,
    format_human_show_results,
    snapshot_error_text,
)
from nbkp.backup.snapshots_models import (
    PruneResult,
    ShowResult,
    SnapshotErrorKind,
    SnapshotResultError,
    SnapshotSkipReason,
)
from nbkp.config import RetentionConfig, SyncSlug
from nbkp.fsprotocol import Snapshot
from nbkp.preflight import SyncErrorKind
from nbkp.snapshotengine.errors import SnapshotOp

_SNAP = Snapshot.from_name("2026-03-06T14:30:00.000Z")
# Remote stderr often ends in a bracketed tag that Rich markup would drop.
_STDERR = "ls: cannot access (code 23) [sender=3.4.1]"
_ERROR = SnapshotResultError(
    kind=SnapshotErrorKind.OPERATION_FAILED,
    operation=SnapshotOp.LIST,
    path="/dst/snapshots",
    message=_STDERR,
)
_FAILED = f"FAILED (list snapshots failed for /dst/snapshots: {_STDERR})"


def _render(
    format_fn: Callable[..., RenderableType],
    results: Sequence[object],
    **kwargs: Any,  # noqa: ANN401 -- forwarded to format_fn
) -> str:
    buffer = StringIO()
    Console(file=buffer, width=200).print(format_fn(results, **kwargs))
    return buffer.getvalue()


def _row(output: str, slug: str) -> str:
    return next(line for line in output.splitlines() if f" {slug} " in line)


class TestShowOutput:
    def test_status_cells(self) -> None:
        output = _render(
            format_human_show_results,
            [
                ShowResult(
                    sync_slug=SyncSlug("ok-sync"),
                    snapshot_mode="hard-link",
                    snapshots=(_SNAP,),
                    latest=_SNAP,
                    retention_rules=RetentionConfig(last=3),
                ),
                ShowResult(
                    sync_slug=SyncSlug("off-sync"),
                    snapshot_mode="none",
                    snapshots=(),
                    latest=None,
                    retention_rules=None,
                    skip_reason=SnapshotSkipReason.NO_SNAPSHOTS,
                ),
                ShowResult(
                    sync_slug=SyncSlug("bad-sync"),
                    snapshot_mode="btrfs",
                    snapshots=(),
                    latest=None,
                    retention_rules=None,
                    error=_ERROR,
                ),
            ],
        )

        ok = _row(output, "ok-sync")
        assert "hard-link" in ok
        assert _SNAP.name in ok
        assert "keep 3" in ok
        assert "OK" in ok
        assert "SKIPPED (no snapshots configured)" in _row(output, "off-sync")
        bad = _row(output, "bad-sync")
        assert "unlimited" in bad
        assert _FAILED in bad
        assert "no backup" not in output

    def test_in_place_snapshots_are_said_to_be_no_backup(self) -> None:
        output = _render(
            format_human_show_results,
            [
                ShowResult(
                    sync_slug=SyncSlug("snapshot-photos"),
                    snapshot_mode="reflink",
                    in_place=True,
                    snapshots=(_SNAP,),
                    latest=_SNAP,
                    retention_rules=RetentionConfig(last=3),
                ),
            ],
        )

        assert "in place" in _row(output, "snapshot-photos")
        assert "they are no backup" in output


class TestPruneOutput:
    def test_status_cells(self) -> None:
        output = _render(
            format_human_prune_results,
            [
                PruneResult(
                    sync_slug=SyncSlug("ok-sync"),
                    deleted=("/dst/snapshots/a", "/dst/snapshots/b"),
                    kept=3,
                    dry_run=True,
                ),
                PruneResult(
                    sync_slug=SyncSlug("off-sync"),
                    deleted=(),
                    kept=0,
                    dry_run=True,
                    skip_reason=SnapshotSkipReason.INACTIVE,
                ),
                PruneResult(
                    sync_slug=SyncSlug("bad-sync"),
                    deleted=(),
                    kept=0,
                    dry_run=True,
                    error=_ERROR,
                ),
            ],
            dry_run=True,
        )

        assert "[dry-run] NBKP prune:" in output
        ok = _row(output, "ok-sync")
        assert " 2 " in ok
        assert " 3 " in ok
        assert "OK" in ok
        assert "SKIPPED (inactive)" in _row(output, "off-sync")
        assert _FAILED in _row(output, "bad-sync")

    def test_uncounted_kept_shows_as_unknown(self) -> None:
        output = _render(
            format_human_prune_results,
            [
                PruneResult(
                    sync_slug=SyncSlug("bad-sync"),
                    deleted=("/dst/snapshots/a",),
                    kept=None,
                    dry_run=False,
                    error=_ERROR,
                ),
            ],
            dry_run=False,
        )

        row = _row(output, "bad-sync")
        assert " ? " in row
        assert " 0 " not in row


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            SnapshotResultError(
                kind=SnapshotErrorKind.INACTIVE,
                preflight_errors=(SyncErrorKind.SOURCE_ENDPOINT_INACTIVE,),
            ),
            "inactive: source endpoint inactive",
        ),
        (
            SnapshotResultError(
                kind=SnapshotErrorKind.PREFLIGHT_ERRORS,
                preflight_errors=(
                    SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE,
                    SyncErrorKind.ENDPOINT_HOST_ERRORS,
                ),
            ),
            (
                "preflight errors: destination endpoint inactive,"
                " a host this sync runs on has tool errors"
            ),
        ),
        (
            SnapshotResultError(
                kind=SnapshotErrorKind.OPERATION_FAILED,
                operation=SnapshotOp.LIST,
                path="/dst/snapshots",
                message="Permission denied",
            ),
            "list snapshots failed for /dst/snapshots: Permission denied",
        ),
    ],
)
def test_snapshot_error_text(error: SnapshotResultError, expected: str) -> None:
    assert snapshot_error_text(error) == expected
