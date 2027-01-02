"""
The whole ``nbkp run`` pipeline, start to end: :func:`run_backup`.

The phases, in order:

1. **Run lock**, when the run writes or mounts a drive (:func:`disks.managed_session`);
2. **Passphrase prefetch**: every configured passphrase, before any device is touched;
3. **Mount**: unlock and mount the mount-managed volumes, filling in the
   mountpoints the config leaves to discovery;
4. **Preflight**: check every sync, reusing what mounting observed, and abort when
   an error is fatal under the strictness (:func:`check_and_run`);
5. **Lock**: record the ids of the places that are new to ``nbkp.lock``, unless it is a
   dry run;
6. **Syncs**, in dependency order, each followed by its snapshot and prune steps
   (:func:`run_checked`);
7. **Umount**: umount and lock the volumes, however the run ends, then clear the
   passphrases and release the lock.

Display-agnostic: a caller follows the phases through a :class:`RunObserver`, and
turns the :class:`RunOutcome` into output and an exit code. ``nbkp sh`` writes the
same phases, minus 1 to 3, 5 and 7, into the scripts it generates.

Below :func:`run_backup` are its preflight-then-syncs half, for callers that mount on
their own terms, and how a run's results are judged.
"""

import shutil
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from nbkp.config import Config, SyncSlug, UmountPolicy, VolumeSlug
from nbkp.disks import (
    MountObservation,
    MountObserver,
    SessionPorts,
    UmountResult,
    any_umount_fatal,
    managed_session,
)
from nbkp.identity.findings import record
from nbkp.lockfile import read_lock_file
from nbkp.policy import Severity, Strictness
from nbkp.preflight import (
    PreflightErrorKind,
    PreflightResult,
    SyncErrorKind,
    SyncStatus,
    aborts_run,
    check_all_syncs,
)
from nbkp.remote.dispatch import WhichFn
from nbkp.sync.orchestration import RunOptions, plan_syncs, run_all_syncs
from nbkp.sync.plan import SyncPlan
from nbkp.sync.results import SyncOutcome, SyncResult, result_severity

__all__ = [
    "BackupPorts",
    "PipelineResult",
    "RunObserver",
    "RunOutcome",
    "SyncCallbacks",
    "check_and_run",
    "fatal_sync_errors",
    "run_backup",
    "run_checked",
    "run_failed",
    "sync_failed",
]


class BackupPorts(SessionPorts, Protocol):
    """
    The host I/O a run needs beyond its mount session's.

    Syncs take theirs (rsync, the clock, the platform) from
    :class:`~nbkp.sync.RunOptions`.
    """

    @property
    def which(self) -> WhichFn:
        """Find a tool on the orchestrator's ``PATH``."""
        ...


class RunObserver(MountObserver):
    """
    Hooks a caller gets as a run advances; each does nothing by default.

    The mount session's hooks, plus preflight's and the syncs'. Subclass it and
    override the hooks you need.
    """

    def on_check_start(self, label: str) -> None:
        """Note that the preflight check *label* (e.g. ``ssh:nas``) is starting."""

    def on_check_end(self, label: str, errors: Sequence[PreflightErrorKind]) -> None:
        """Note that the check *label* ended, with the errors it found."""

    def on_checks_done(self, config: Config, preflight: PreflightResult) -> None:
        """
        Note that preflight is over, whether or not the run goes on.

        *config* is the run's, with the discovered mountpoints filled in.
        """

    def on_sync_start(self, slug: SyncSlug) -> None:
        """Note that the sync *slug* is about to run."""

    def on_sync_output(self, chunk: str) -> None:
        """Receive the engine's output as it arrives, in chunks."""

    def on_sync_end(self, slug: SyncSlug, result: SyncResult) -> None:
        """Note how the sync *slug* went."""


@dataclass(frozen=True)
class RunOutcome:
    """What a run did, for the caller to report."""

    config: Config
    """The run's config, with the discovered mountpoints filled in."""
    pipeline: PipelineResult
    """Preflight's result, and the syncs' when preflight let them run."""
    umount_results: list[UmountResult]
    """How unmounting and locking each volume went."""
    strictness: Strictness
    """Whether a host out of reach is a failure."""

    @property
    def failed(self) -> bool:
        """
        Whether the run exits non-zero.

        Preflight aborted it, a sync failed under its strictness, or a volume could not
        be unmounted or locked afterwards.
        """
        return run_failed(self.pipeline, self.umount_results, self.strictness)


def run_backup(
    config: Config,
    options: RunOptions,
    ports: BackupPorts,
    observer: RunObserver | None = None,
    *,
    lock_file: Path,
    mount: bool = True,
    umount: UmountPolicy | None = None,
    exclude_locations: Collection[str] = (),
) -> RunOutcome:
    """
    Run every phase of a backup, from the run lock to the umount.

    *options* carries the run's choices (strictness, dry run, sync selection,
    resolved endpoints) and the syncs' ports. *lock_file* has the ids of the places that
    the syncs are meant to use, and gets those that are new. *mount* ``False`` leaves
    the drives as they are; *umount* overrides the umount policy of every volume
    (``run --umount``). *exclude_locations* are the locations whose endpoints are left
    out (``--exclude-location``).

    Raises :class:`~nbkp.runlock.RunLockError`, before anything is mounted, when
    another command holds the run lock, and :class:`~nbkp.lockfile.LockFileError` when
    *lock_file* cannot be read. Whatever else a phase raises propagates
    after the volumes are unmounted; *observer* has seen their umount results.
    """
    watch = observer if observer is not None else RunObserver()
    resolved = options.resolved_endpoints
    with managed_session(
        config,
        resolved,
        ports,
        watch,
        writes=not options.dry_run,
        mount=mount,
        umount=umount,
    ) as session:
        pipeline = check_and_run(
            session.config,
            replace(options, credential_fn=session.credential_fn),
            lock_file=lock_file,
            on_check_start=watch.on_check_start,
            on_check_end=watch.on_check_end,
            on_checks_done=lambda preflight: watch.on_checks_done(
                session.config,
                preflight,
            ),
            callbacks=SyncCallbacks(
                on_sync_output=watch.on_sync_output,
                on_sync_start=watch.on_sync_start,
                on_sync_end=watch.on_sync_end,
            ),
            mount_observations=dict(session.observations),
            exclude_locations=exclude_locations,
            which=ports.which,
        )
    return RunOutcome(
        session.config,
        pipeline,
        session.umount_results,
        options.strictness,
    )


@dataclass(frozen=True)
class PipelineResult:
    """
    The outcome of :func:`check_and_run`: the preflight result, the plans and results.

    *plans* holds the plan of each selected sync preflight found active, decided
    before any sync ran.
    """

    preflight: PreflightResult
    results: list[SyncResult]
    """Empty when preflight found fatal errors and syncs were not executed."""
    has_preflight_errors: bool
    has_sync_failures: bool
    """True when any result is fatal under the strictness (see ``sync_failed``);
    False when preflight aborted the run, as no sync ran."""
    plans: tuple[SyncPlan, ...] = ()

    def attempted_plans(self) -> list[SyncPlan]:
        """
        Return the plans of the syncs the run attempted.

        Those that succeeded or failed in a step: a cancelled or skipped sync runs
        nothing. ``run --dry-run`` previews these plans, the commands a real run
        would execute.
        """
        attempted = {
            r.sync_slug
            for r in self.results
            if r.outcome in {SyncOutcome.SUCCESS, SyncOutcome.FAILED}
        }
        return [plan for plan in self.plans if plan.sync_slug in attempted]


@dataclass(frozen=True)
class SyncCallbacks:
    """
    Hooks the caller gets as syncs run, each optional.

    ``on_sync_output`` gets the engine's output as it arrives; ``on_sync_start``
    the slug of the sync about to run; ``on_sync_end`` its slug and result.
    """

    on_sync_output: Callable[[str], None] | None = None
    on_sync_start: Callable[[SyncSlug], None] | None = None
    on_sync_end: Callable[[SyncSlug, SyncResult], None] | None = None


def sync_failed(result: SyncResult, strictness: Strictness) -> bool:
    """
    Whether *result* makes the run fail under *strictness*.

    Runtime failures, and cancellations caused by one, always do.  Skips
    and cancellations rooted in expected inactivity only do under
    ``ignore-none``; skips for infrastructure errors always do.  A disabled
    sync, and what it cancels, never does.
    """
    return result_severity(result, strictness) is Severity.ERROR


def check_and_run(
    config: Config,
    options: RunOptions,
    *,
    lock_file: Path,
    on_check_start: Callable[[str], None] | None = None,
    on_check_end: Callable[[str, Sequence[PreflightErrorKind]], None] | None = None,
    on_checks_done: Callable[[PreflightResult], None] | None = None,
    callbacks: SyncCallbacks | None = None,
    mount_observations: dict[VolumeSlug, MountObservation] | None = None,
    exclude_locations: Collection[str] = (),
    which: WhichFn = shutil.which,
) -> PipelineResult:
    """
    Run preflight checks, then execute syncs if no fatal errors.

    Parameters
    ----------
    config:
        The loaded config.
    options:
        The run's choices, shared by preflight and the syncs; its
        ``strictness`` controls how preflight errors are treated (see
        :class:`~nbkp.policy.Strictness`).
    lock_file:
        Has the ids of the places that the syncs are meant to use. What is new is added
        to it before any sync starts, but in a dry run.
    on_check_start:
        Called before each check with its label (e.g. ``"ssh:localhost"``).
    on_check_end:
        Called after each check with its label and its errors.
    on_checks_done:
        Called after preflight completes but before syncs start, whether
        or not there are fatal errors, so the CLI can print the check
        table in both cases.
    callbacks:
        Called as each sync starts and ends.
    mount_observations:
        What mounting observed, so preflight reuses it instead of re-probing.
    exclude_locations:
        Locations whose endpoints are left out (``--exclude-location``).
    which:
        Finds tools on the orchestrator.

    """
    preflight = check_all_syncs(
        config,
        on_check_start=on_check_start,
        on_check_end=on_check_end,
        only_syncs=options.only_syncs,
        resolved_endpoints=options.resolved_endpoints,
        dry_run=options.dry_run,
        mount_observations=mount_observations,
        exclude_locations=exclude_locations,
        lock=read_lock_file(lock_file),
        credential_fn=options.credential_fn,
        platform=options.platform,
        run=options.run_command,
        which=which,
    )
    if preflight.identity is not None and not options.dry_run:
        recorded = record(lock_file, preflight.identity)
        preflight = preflight.with_recorded(recorded, config)
    if on_checks_done is not None:
        on_checks_done(preflight)
    return run_checked(config, preflight, options, callbacks)


def run_checked(
    config: Config,
    preflight: PreflightResult,
    options: RunOptions,
    callbacks: SyncCallbacks | None = None,
) -> PipelineResult:
    """
    Run the syncs unless *preflight* aborts the run, and judge their results.

    The second half of :func:`check_and_run`: :func:`~nbkp.preflight.aborts_run` says
    which errors abort it under the options' strictness.
    """
    strictness = options.strictness
    if any(aborts_run(s, strictness) for s in preflight.sync_statuses.values()):
        return PipelineResult(
            preflight=preflight,
            results=[],
            has_preflight_errors=True,
            has_sync_failures=False,
        )
    else:
        plans = plan_syncs(config, preflight.sync_statuses, options)
        cb = callbacks or SyncCallbacks()
        results = run_all_syncs(
            config,
            preflight.sync_statuses,
            options,
            plans,
            on_sync_output=cb.on_sync_output,
            on_sync_start=cb.on_sync_start,
            on_sync_end=cb.on_sync_end,
        )
        return PipelineResult(
            preflight=preflight,
            results=results,
            has_preflight_errors=False,
            has_sync_failures=any(sync_failed(r, strictness) for r in results),
            plans=tuple(plans.values()),
        )


def fatal_sync_errors(
    sync_statuses: dict[SyncSlug, SyncStatus],
    strictness: Strictness,
) -> dict[SyncSlug, list[SyncErrorKind]]:
    """Errors of the syncs that made preflight abort under *strictness*."""
    return {
        slug: sorted(s.errors)
        for slug, s in sync_statuses.items()
        if aborts_run(s, strictness)
    }


def run_failed(
    pipeline: PipelineResult,
    umount_results: list[UmountResult],
    strictness: Strictness,
) -> bool:
    """
    Return whether a run exits non-zero.

    Preflight aborted it, a sync failed under its strictness, or a volume could not be
    unmounted or locked afterwards (a drive possibly left mounted or unlocked). That
    its host is out of reach only counts under ``Strictness.IGNORE_NONE``.
    """
    return (
        pipeline.has_preflight_errors
        or pipeline.has_sync_failures
        or any_umount_fatal(umount_results, strictness)
    )
