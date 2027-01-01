"""The results of ``snapshots show`` and ``snapshots prune``, one per sync."""

import enum

from pydantic import BaseModel, ConfigDict, computed_field, field_serializer

from nbkp.config import RetentionConfig, SyncSlug
from nbkp.fsprotocol import Snapshot
from nbkp.preflight import SyncErrorKind
from nbkp.snapshotengine.errors import SnapshotOp, SnapshotOperationError


class SnapshotSkipReason(enum.StrEnum):
    """
    Why a sync was left out of ``snapshots show`` / ``snapshots prune``.

    A skip is never a failure: failures go in the result's ``error``.
    """

    NO_SNAPSHOTS = enum.auto()
    NO_RETENTION = enum.auto()
    INACTIVE = enum.auto()


class SnapshotErrorKind(enum.StrEnum):
    """How a sync failed in ``snapshots show`` / ``snapshots prune``."""

    INACTIVE = enum.auto()
    """Expected inactivity, fatal under ``--strictness ignore-none``."""
    PREFLIGHT_ERRORS = enum.auto()
    OPERATION_FAILED = enum.auto()
    """Listing, reading ``latest`` or deleting a snapshot failed."""


class SnapshotResultError(BaseModel):
    """
    Why a sync failed in ``snapshots show`` / ``snapshots prune``.

    The preflight errors and the snapshot operation serialize as their
    stable codes (enum member names); the output layer renders the text.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: SnapshotErrorKind
    preflight_errors: tuple[SyncErrorKind, ...] = ()
    operation: SnapshotOp | None = None
    path: str | None = None
    message: str | None = None
    """The failed operation's stderr or error message."""

    @staticmethod
    def from_operation(error: SnapshotOperationError) -> SnapshotResultError:
        """Return the result error for a failed snapshot operation."""
        return SnapshotResultError(
            kind=SnapshotErrorKind.OPERATION_FAILED,
            operation=error.op,
            path=error.path,
            message=error.stderr.strip(),
        )

    @field_serializer("preflight_errors")
    def _serialize_codes(self, errors: tuple[SyncErrorKind, ...]) -> list[str]:
        return [e.name for e in errors]

    @field_serializer("operation")
    def _serialize_operation(self, op: SnapshotOp | None) -> str | None:
        return op.name if op is not None else None


class PruneResult(BaseModel):
    """
    The result of pruning one sync's destination.

    ``deleted`` names the snapshots removed (or that would be, on a dry
    run), including those removed before a failure; ``kept`` counts the
    snapshots left afterwards, ``None`` when they could not be counted.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    sync_slug: SyncSlug
    deleted: tuple[str, ...]
    kept: int | None
    dry_run: bool
    skip_reason: SnapshotSkipReason | None = None
    error: SnapshotResultError | None = None

    @computed_field
    @property
    def skipped(self) -> bool:
        """Return whether the sync was skipped rather than processed."""
        return self.skip_reason is not None


class ShowResult(BaseModel):
    """One sync's snapshots, its ``latest`` snapshot and which it keeps."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sync_slug: SyncSlug
    snapshot_mode: str
    in_place: bool = False
    """Whether they are of a source, on its own drive, and so no backup."""
    snapshots: tuple[Snapshot, ...]
    latest: Snapshot | None
    retention_rules: RetentionConfig | None
    skip_reason: SnapshotSkipReason | None = None
    error: SnapshotResultError | None = None

    @computed_field
    @property
    def skipped(self) -> bool:
        """Return whether the sync was skipped rather than processed."""
        return self.skip_reason is not None
