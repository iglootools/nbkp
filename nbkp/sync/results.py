"""The result of a sync: its outcome, why it did not succeed, and its warnings."""

import subprocess
from enum import StrEnum, auto

from pydantic import BaseModel, ConfigDict, computed_field, model_validator

from nbkp.config import SyncSlug
from nbkp.policy import Severity, Strictness, classify_severity
from nbkp.preflight import SyncErrorKind
from nbkp.snapshotengine.errors import (
    SnapshotOp,
    SnapshotOperationError,
    SnapshotOutOfOrderError,
)


class SyncOutcome(StrEnum):
    """
    How a sync ended.

    Succeeded, failed in a step that ran, cancelled because an upstream sync did
    not succeed, or skipped by preflight.
    """

    SUCCESS = auto()
    FAILED = auto()
    CANCELLED = auto()
    SKIPPED = auto()


class SyncFailureKind(StrEnum):
    """Why a sync did not succeed.  ``None`` on a successful result."""

    # FAILED: the sync ran and a step failed.
    RSYNC = auto()
    """rsync exited non-zero, or could not be started (SSH, spawn)."""
    COMMAND = auto()
    """A command sync's command exited non-zero, or could not be started."""
    GIT = auto()
    """A git or forge sync could not mirror a repository, or could not start git."""
    LISTING = auto()
    """The repositories of a forge sync could not be listed, so nothing ran."""
    RCLONE = auto()
    """rclone exited non-zero, or could not be started."""
    RESTIC = auto()
    """restic could not back up all files, or forget old snapshots, or start."""
    BORG = auto()
    """Borg could not back up all files, or prune old archives, or start."""
    DATABASE = auto()
    """A database could not be dumped, or its tool could not be started."""
    SENTINEL_LOST = auto()
    """The tool of a command or rclone sync deleted an endpoint's sentinel."""
    CREDENTIAL = auto()
    """A credential the sync needs could not be retrieved, so nothing ran."""
    FLUSH = auto()
    """What the engine wrote could not all reach the destination's disk."""
    MKDIR = auto()
    """The hard-link snapshot directory could not be created."""
    SNAPSHOT = auto()
    """The snapshot of ``staging/`` could not be taken."""
    SYMLINK = auto()
    """The ``latest`` symlink could not be updated."""
    ORPHAN_CLEANUP = auto()
    """A failed sync's half-written snapshot could not be removed, so no new one was
    made: moving ``latest`` past it would make it pass for a complete snapshot."""

    # SKIPPED: preflight kept the sync from running.
    INACTIVE = auto()
    """Expected inactivity: a missing sentinel, an unreachable host."""
    DRY_RUN_PENDING = auto()
    """Dry run: the source snapshot only exists once the upstream really runs."""
    PREFLIGHT = auto()
    """Infrastructure errors, and presence could not be proven."""
    DISABLED = auto()
    """The sync is ``enabled: false``: never run, and never fatal."""

    # CANCELLED: an upstream sync did not succeed.
    UPSTREAM_FAILED = auto()
    """An upstream sync failed (directly or transitively)."""
    UPSTREAM_SKIPPED = auto()
    """An upstream sync was skipped (directly or transitively)."""
    UPSTREAM_DISABLED = auto()
    """An upstream sync is disabled (directly or transitively)."""


_OUTCOME_BY_FAILURE: dict[SyncFailureKind, SyncOutcome] = {
    SyncFailureKind.RSYNC: SyncOutcome.FAILED,
    SyncFailureKind.COMMAND: SyncOutcome.FAILED,
    SyncFailureKind.GIT: SyncOutcome.FAILED,
    SyncFailureKind.LISTING: SyncOutcome.FAILED,
    SyncFailureKind.RCLONE: SyncOutcome.FAILED,
    SyncFailureKind.RESTIC: SyncOutcome.FAILED,
    SyncFailureKind.BORG: SyncOutcome.FAILED,
    SyncFailureKind.DATABASE: SyncOutcome.FAILED,
    SyncFailureKind.SENTINEL_LOST: SyncOutcome.FAILED,
    SyncFailureKind.CREDENTIAL: SyncOutcome.FAILED,
    SyncFailureKind.FLUSH: SyncOutcome.FAILED,
    SyncFailureKind.MKDIR: SyncOutcome.FAILED,
    SyncFailureKind.SNAPSHOT: SyncOutcome.FAILED,
    SyncFailureKind.SYMLINK: SyncOutcome.FAILED,
    SyncFailureKind.ORPHAN_CLEANUP: SyncOutcome.FAILED,
    SyncFailureKind.INACTIVE: SyncOutcome.SKIPPED,
    SyncFailureKind.DRY_RUN_PENDING: SyncOutcome.SKIPPED,
    SyncFailureKind.PREFLIGHT: SyncOutcome.SKIPPED,
    SyncFailureKind.DISABLED: SyncOutcome.SKIPPED,
    SyncFailureKind.UPSTREAM_FAILED: SyncOutcome.CANCELLED,
    SyncFailureKind.UPSTREAM_SKIPPED: SyncOutcome.CANCELLED,
    SyncFailureKind.UPSTREAM_DISABLED: SyncOutcome.CANCELLED,
}

#: Failures that originate in a step that actually ran (or in a cascade
#: from one): fatal under every strictness.
RUNTIME_FAILURES: frozenset[SyncFailureKind] = frozenset(
    {
        SyncFailureKind.RSYNC,
        SyncFailureKind.COMMAND,
        SyncFailureKind.GIT,
        SyncFailureKind.LISTING,
        SyncFailureKind.RCLONE,
        SyncFailureKind.RESTIC,
        SyncFailureKind.BORG,
        SyncFailureKind.DATABASE,
        SyncFailureKind.SENTINEL_LOST,
        SyncFailureKind.CREDENTIAL,
        SyncFailureKind.FLUSH,
        SyncFailureKind.MKDIR,
        SyncFailureKind.SNAPSHOT,
        SyncFailureKind.SYMLINK,
        SyncFailureKind.ORPHAN_CLEANUP,
        SyncFailureKind.UPSTREAM_FAILED,
    },
)

#: Non-runs rooted in a disabled sync: never fatal, under any strictness,
#: since nobody asked for that sync to run.
DISABLED_FAILURES: frozenset[SyncFailureKind] = frozenset(
    {SyncFailureKind.DISABLED, SyncFailureKind.UPSTREAM_DISABLED},
)

#: Non-runs rooted in expected inactivity.
_INACTIVE_FAILURES: frozenset[SyncFailureKind] = frozenset(
    {
        SyncFailureKind.INACTIVE,
        SyncFailureKind.DRY_RUN_PENDING,
        SyncFailureKind.UPSTREAM_SKIPPED,
    },
)


class SyncWarningKind(StrEnum):
    """What went wrong without failing the sync."""

    ORPHAN_CLEANUP = auto()
    """Orphaned snapshots could not be looked for, because ``latest`` is
    absent or the listing failed. A deletion that fails is a failure instead."""
    PRUNE = auto()
    """Best-effort: old snapshots could not be pruned."""
    SNAPSHOT_DIR_CLEANUP = auto()
    """Best-effort: a failed sync's snapshot directory could not be removed."""
    VANISHED_FILES = auto()
    """Files vanished from the source during the transfer, which the sync's
    ``vanished-files: warn`` accepts."""
    MIRROR_KEPT = auto()
    """A git or forge sync kept mirrors whose repository is no longer in its source."""
    LFS_NOT_INSTALLED = auto()
    """Some mirrors lack the files that Git LFS keeps elsewhere: the host has no
    ``git-lfs``."""
    LFS_FILES_GONE = auto()
    """Some mirrors lack LFS files that their server no longer has."""
    DUMP_INCONSISTENT = auto()
    """Some MySQL or MariaDB tables have no transactions, so what changed during the
    dump may be half in it."""
    NOT_PREVIEWED = auto()
    """Dry run: the command was not run, since the sync has no ``dry-run-args``."""
    FOLDER_OVERLAP = auto()
    """The sync shares its folder on the service with *other_sync*, as the config asks,
    and both write *path*."""


class SyncWarning(BaseModel):
    """
    What went wrong without failing a sync, and the facts that explain it.

    A best-effort snapshot step sets *op*, *path* and *stderr* from the
    :class:`SnapshotOperationError` it caught; ``VANISHED_FILES`` sets *exit_code*,
    rsync's, ``MIRROR_KEPT``, ``LFS_NOT_INSTALLED`` and ``LFS_FILES_GONE`` the *mirrors*
    they are about, ``DUMP_INCONSISTENT`` the *databases*, and ``FOLDER_OVERLAP``
    *other_sync*, the *path* that both write and, if it is the same only where the
    storage ignores case or how accents are encoded, its *other_path* for that sync. The
    message users see is rendered by ``nbkp.sync.output``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: SyncWarningKind
    op: SnapshotOp | None = None
    path: str | None = None
    stderr: str | None = None
    exit_code: int | None = None
    mirrors: tuple[str, ...] | None = None
    databases: tuple[str, ...] | None = None
    other_sync: SyncSlug | None = None
    other_path: str | None = None

    @classmethod
    def snapshot_failed(
        cls,
        kind: SyncWarningKind,
        error: SnapshotOperationError,
    ) -> SyncWarning:
        """Return the warning of a best-effort snapshot step that raised *error*."""
        return cls(kind=kind, op=error.op, path=error.path, stderr=error.stderr.strip())


class SnapshotFailure(BaseModel):
    """
    The facts of the snapshot step that failed a sync.

    *op*, *path* and *stderr* come from the :class:`SnapshotOperationError` the step
    raised; *latest* is set when the new snapshot would not have come after the latest
    one, which it names. The message users see is rendered by ``nbkp.sync.output``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    op: SnapshotOp
    path: str
    stderr: str = ""
    latest: str | None = None

    @classmethod
    def from_error(cls, error: SnapshotOperationError) -> SnapshotFailure:
        """Return the facts of the snapshot step that raised *error*."""
        return cls(
            op=error.op,
            path=error.path,
            stderr=error.stderr.strip(),
            latest=error.latest if isinstance(error, SnapshotOutOfOrderError) else None,
        )


class SyncResult(BaseModel):
    """
    The result of one sync.

    ``failure`` says why a sync did not succeed and determines ``outcome``;
    ``snapshot_failure`` and ``transport_error`` hold the facts of a failed step,
    ``cancelled_by`` the upstream of a cancelled sync, and ``preflight_errors`` the
    errors that kept a skipped sync from running. The message users see is rendered
    by ``nbkp.sync.output``. Prefer the constructors (:meth:`succeeded`,
    :meth:`failed`, :meth:`skipped`, :meth:`cancelled`), which keep the two consistent.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    sync_slug: SyncSlug
    outcome: SyncOutcome
    dry_run: bool
    exit_code: int | None = None
    """The engine's; ``None`` when it did not run to completion."""
    output: str = ""
    """The engine's merged stdout and stderr; only their last 65,536 characters."""
    failure: SyncFailureKind | None = None
    cancelled_by: SyncSlug | None = None
    """For a cancelled sync, the upstream sync whose result caused it."""
    snapshot_failure: SnapshotFailure | None = None
    """For a sync failed in a snapshot step (``MKDIR``, ``SNAPSHOT``, ``SYMLINK``,
    ``ORPHAN_CLEANUP``), what failed and where."""
    transport_error: str | None = None
    """For an ``RSYNC``, ``COMMAND`` or ``GIT`` failure that kept the engine from
    running (SSH, spawn), the error's message. For a ``LISTING`` failure, the
    forge's."""
    flush_error: str | None = None
    """For a ``FLUSH`` failure, what the flush said."""
    lost_sentinel: str | None = None
    """For a ``SENTINEL_LOST`` failure, the endpoint and the sentinel it lost."""
    missing_credential: str | None = None
    """For a ``CREDENTIAL`` failure, the id of the credential."""
    preflight_errors: tuple[SyncErrorKind, ...] = ()
    """For a skipped sync, its preflight errors (cascade pointers included)."""
    service_refusal: str = ""
    """For a sync skipped because its service refused, what the service said."""
    snapshot_path: str | None = None
    pruned_paths: tuple[str, ...] | None = None
    warnings: tuple[SyncWarning, ...] = ()

    @computed_field
    @property
    def success(self) -> bool:
        """Return whether the sync succeeded; serialized with the result."""
        return self.outcome is SyncOutcome.SUCCESS

    @model_validator(mode="after")
    def _check_consistency(self) -> SyncResult:
        expected = (
            SyncOutcome.SUCCESS
            if self.failure is None
            else _OUTCOME_BY_FAILURE[self.failure]
        )
        if self.outcome is not expected:
            msg = f"outcome {self.outcome.value} contradicts failure {self.failure}"
            raise ValueError(msg)
        if (self.cancelled_by is not None) != (expected is SyncOutcome.CANCELLED):
            msg = "cancelled_by is set exactly when the sync is cancelled"
            raise ValueError(msg)
        return self

    @staticmethod
    def succeeded(
        slug: SyncSlug,
        *,
        dry_run: bool = False,
        proc: subprocess.CompletedProcess[str] | None,
        snapshot_path: str | None = None,
        pruned_paths: tuple[str, ...] | None = None,
        warnings: tuple[SyncWarning, ...] = (),
    ) -> SyncResult:
        """
        Return the result of a sync whose engine's run *proc* succeeded.

        ``None`` when a dry run had nothing to run. Its output keeps stderr too: rsync
        writes its warnings there.
        """
        return SyncResult(
            sync_slug=slug,
            outcome=SyncOutcome.SUCCESS,
            dry_run=dry_run,
            exit_code=proc.returncode if proc is not None else None,
            output=proc.stdout + proc.stderr if proc is not None else "",
            snapshot_path=snapshot_path,
            pruned_paths=pruned_paths,
            warnings=warnings,
        )

    @staticmethod
    def failed(
        slug: SyncSlug,
        *,
        dry_run: bool = False,
        failure: SyncFailureKind,
        snapshot_failure: SnapshotFailure | None = None,
        transport_error: str | None = None,
        flush_error: str | None = None,
        lost_sentinel: str | None = None,
        missing_credential: str | None = None,
        exit_code: int | None = None,
        output: str = "",
        warnings: tuple[SyncWarning, ...] = (),
    ) -> SyncResult:
        """
        Return the result of a sync that ran and failed at the step *failure* names.

        *snapshot_failure* holds the facts of a failed snapshot step,
        *transport_error* the error that kept the engine from running,
        *flush_error* what a failed flush said,
        *missing_credential* the credential that did, and *lost_sentinel* the sentinel
        the engine deleted; *exit_code* and *output* are the
        engine's, when it ran.
        """
        return SyncResult(
            sync_slug=slug,
            outcome=SyncOutcome.FAILED,
            dry_run=dry_run,
            exit_code=exit_code,
            output=output,
            failure=failure,
            snapshot_failure=snapshot_failure,
            transport_error=transport_error,
            flush_error=flush_error,
            lost_sentinel=lost_sentinel,
            missing_credential=missing_credential,
            warnings=warnings,
        )

    @staticmethod
    def skipped(
        slug: SyncSlug,
        *,
        dry_run: bool,
        failure: SyncFailureKind,
        preflight_errors: tuple[SyncErrorKind, ...],
        service_refusal: str = "",
    ) -> SyncResult:
        """
        Return the result of a sync that *preflight_errors* kept from running.

        *service_refusal* is what its service said, when that refused.
        """
        return SyncResult(
            sync_slug=slug,
            outcome=SyncOutcome.SKIPPED,
            dry_run=dry_run,
            failure=failure,
            preflight_errors=preflight_errors,
            service_refusal=service_refusal,
        )

    @staticmethod
    def cancelled(
        slug: SyncSlug,
        *,
        dry_run: bool,
        failure: SyncFailureKind,
        upstream: SyncSlug,
    ) -> SyncResult:
        """
        Return the result of a sync cancelled because *upstream* did not succeed.

        *failure* says whether *upstream* failed, was skipped or is disabled.
        """
        return SyncResult(
            sync_slug=slug,
            outcome=SyncOutcome.CANCELLED,
            dry_run=dry_run,
            failure=failure,
            cancelled_by=upstream,
        )

    def as_dry_run(self) -> SyncResult:
        """
        Return a copy labelled as a dry run's.

        A sync's steps build the result a run gives; the run labels it when it only
        previewed them.
        """
        return self.model_copy(update={"dry_run": True})

    def with_warnings(self, warnings: tuple[SyncWarning, ...]) -> SyncResult:
        """Return a copy with *warnings* appended."""
        return self.model_copy(update={"warnings": (*self.warnings, *warnings)})


def result_severity(
    result: SyncResult,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
) -> Severity:
    """
    Return the severity of a sync's result under *strictness*.

    Runtime failures, and cancellations caused by one, are errors under every
    strictness. Non-runs rooted in expected inactivity follow the strictness policy for
    inactive errors, and syncs skipped for infrastructure errors follow the policy for
    infrastructure errors. A disabled sync, and what it cancels, is never more than a
    warning. ``ERROR`` is exactly what makes ``run`` exit non-zero.
    """
    match result.failure:
        case None:
            return Severity.OK
        case kind if kind in RUNTIME_FAILURES:
            return Severity.ERROR
        case kind if kind in DISABLED_FAILURES:
            return Severity.WARNING
        case kind:
            return classify_severity(
                is_inactive=kind in _INACTIVE_FAILURES,
                strictness=strictness,
            )
