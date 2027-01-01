"""Rich rendering of syncs: the plans ``run --dry-run`` previews, and the results."""

import shlex
from collections.abc import Sequence

from rich.console import RenderableType
from rich.table import Table
from rich.text import Text

from nbkp.config import Config, LocalVolume, RemoteVolume, SyncSlug
from nbkp.kebab import kebab
from nbkp.preflight import SyncErrorKind
from nbkp.preflight.output import format_problems
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.snapshotengine.common import destination_volume
from nbkp.snapshotengine.output import retention_display as _retention_display
from nbkp.sync.plan import SyncPlan
from nbkp.sync.results import (
    SnapshotFailure,
    SyncFailureKind,
    SyncOutcome,
    SyncResult,
    SyncWarning,
    SyncWarningKind,
)
from nbkp.syncengine.restic.engine import INCOMPLETE_EXIT_CODE
from nbkp.theme import dry_run_table_title


def _build_sync_commands_section(plans: Sequence[SyncPlan]) -> list[RenderableType]:
    rows = [plan for plan in plans if plan.transfer_summary or plan.transfer_args]
    if not rows:
        return []
    table = Table(title=dry_run_table_title("Sync commands:", dry_run=True))
    table.add_column("Sync", style="bold")
    table.add_column("Command")

    for plan in rows:
        # Text, not str: rsync filter rules and paths may contain "[...]",
        # which Rich would parse as a style tag and drop from the preview.
        lines = [
            *(plan.transfer_summary or [shlex.join(plan.transfer_args)]),
            *(
                f"with {name} from the credential '{credential_id}'"
                for name, credential_id in plan.credentials.items()
            ),
        ]
        table.add_row(plan.sync_slug, Text("\n".join(lines)))

    return [Text(""), table]


def _build_snapshot_commands_section(
    plans: Sequence[SyncPlan],
) -> list[RenderableType]:
    """
    Return the table of each plan's snapshot commands, with the plan's retention.

    Joined with ``shlex.join``, so a path with a space copies as one word.
    """
    rows = [plan for plan in plans if plan.snapshot_steps]
    if not rows:
        return []
    table = Table(title=dry_run_table_title("Snapshot commands:", dry_run=True))
    table.add_column("Sync", style="bold")
    table.add_column("Mode")
    table.add_column("Commands")
    table.add_column("Retention")

    for plan in rows:
        commands = "\n".join(shlex.join(step.args) for step in plan.snapshot_steps)
        table.add_row(
            plan.sync_slug,
            plan.snapshot_mode,
            Text(commands),
            _retention_display(plan.retention_rules),
        )

    return [Text(""), table]


def build_run_preview_sections(plans: Sequence[SyncPlan]) -> list[RenderableType]:
    """
    Return the tables of the commands ``run`` would execute, from its *plans*.

    The caller passes the plans of the syncs the run attempts (see
    ``PipelineResult.attempted_plans``). Each sync's own command, then the snapshot
    commands; a table with no row is left out. Shown by ``run --dry-run``, so each
    title carries the dry-run label.
    """
    return [
        *_build_sync_commands_section(plans),
        *_build_snapshot_commands_section(plans),
    ]


def _format_snapshot_display(
    snapshot_path: str,
    sync_slug: SyncSlug,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
) -> str:
    sync = config.syncs[sync_slug]
    match destination_volume(sync, config):
        case RemoteVolume() as vol:
            ep = resolved_endpoints[vol.slug]
            return f"{ep.server.host}:{snapshot_path}"
        case LocalVolume():
            return snapshot_path


def _outcome_text(outcome: SyncOutcome) -> Text:
    match outcome:
        case SyncOutcome.SUCCESS:
            return Text("OK", style="green")
        case SyncOutcome.CANCELLED:
            return Text("CANCELLED", style="yellow")
        case SyncOutcome.SKIPPED:
            return Text("SKIPPED", style="dim")
        case SyncOutcome.FAILED:
            return Text("FAILED", style="red")


# The last lines: rsync prints its error at the end, after any progress lines.
_FAILED_OUTPUT_LINES = 5


def _skip_reason(r: SyncResult) -> str:
    # Of some errors, the service only said a name: that of another sync, or an id.
    if SyncErrorKind.SERVICE_FOLDER_NOT_MARKED in r.preflight_errors:
        introduction = "it is the folder of "
    elif SyncErrorKind.SERVICE_REPOSITORY_NOT_CONFIRMED in r.preflight_errors:
        introduction = "its id is "
    else:
        introduction = ""
    said = f" ({introduction}{r.service_refusal})" if r.service_refusal else ""
    problems = format_problems(r.preflight_errors) or "unknown"
    return f"Error: Sync not active: {problems}{said}"


def _result_details(
    r: SyncResult,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
) -> list[str]:
    return [
        *(
            [f"Error: {message}"]
            if (message := sync_failure_message(r)) is not None
            else []
        ),
        *([_skip_reason(r)] if r.outcome is SyncOutcome.SKIPPED else []),
        *(
            [
                "Snapshot: "
                + _format_snapshot_display(
                    r.snapshot_path,
                    r.sync_slug,
                    config,
                    resolved_endpoints,
                ),
            ]
            if r.snapshot_path is not None
            else []
        ),
        *(
            [f"Pruned: {len(r.pruned_paths)} snapshot(s)"]
            if r.pruned_paths is not None and len(r.pruned_paths) > 0
            else []
        ),
        *(f"Warning: {sync_warning_message(w)}" for w in r.warnings),
        *(
            r.output.strip().split("\n")[-_FAILED_OUTPUT_LINES:]
            if r.output and not r.success
            else []
        ),
    ]


def build_human_results_sections(
    results: list[SyncResult],
    *,
    dry_run: bool,
    config: Config,
    resolved_endpoints: ResolvedEndpoints,
) -> list[RenderableType]:
    """
    Return the table of sync results: each sync's status and details.

    The details are the error, the skip reason, the snapshot taken, the snapshots
    pruned, the warnings, and the last lines of the engine's output for a failed sync.
    """
    table = Table(
        title=dry_run_table_title("Sync results:", dry_run=dry_run),
    )
    table.add_column("Name", style="bold")
    table.add_column("Status")
    table.add_column("Details")

    for r in results:
        # Text, not str: details carry rsync's own output, which uses square
        # brackets liberally ("rsync error: ... [sender=3.4.1]") and would be
        # silently eaten by Rich's markup parser.
        table.add_row(
            r.sync_slug,
            _outcome_text(r.outcome),
            Text("\n".join(_result_details(r, config, resolved_endpoints))),
        )

    return [table]


def sync_failure_message(result: SyncResult) -> str | None:
    """
    Render the sentence that says why a sync failed or was cancelled.

    ``None`` for a sync that succeeded or was skipped: the skip reason is rendered
    from its preflight errors.
    """
    match result.failure:
        case (
            None
            | SyncFailureKind.INACTIVE
            | SyncFailureKind.DRY_RUN_PENDING
            | SyncFailureKind.PREFLIGHT
            | SyncFailureKind.DISABLED
        ):
            return None
        case SyncFailureKind.RSYNC:
            return (
                result.transport_error
                if result.transport_error is not None
                else f"rsync exited with code {result.exit_code}"
            )
        case SyncFailureKind.COMMAND:
            return (
                result.transport_error
                if result.transport_error is not None
                else f"The command exited with code {result.exit_code}"
            )
        case SyncFailureKind.GIT:
            return (
                result.transport_error
                if result.transport_error is not None
                else "Some repositories could not be mirrored"
            )
        case SyncFailureKind.LISTING:
            return f"Could not list the repositories: {result.transport_error}"
        case SyncFailureKind.RCLONE:
            return (
                result.transport_error
                if result.transport_error is not None
                else f"rclone exited with code {result.exit_code}"
            )
        case SyncFailureKind.RESTIC:
            return (
                result.transport_error
                if result.transport_error is not None
                else "Some files could not be read, so the new snapshot lacks them, and"
                " no older one was deleted"
                if result.exit_code == INCOMPLETE_EXIT_CODE
                else f"restic exited with code {result.exit_code}"
            )
        case SyncFailureKind.DATABASE:
            return (
                result.transport_error
                if result.transport_error is not None
                else "Some databases could not be dumped"
            )
        case SyncFailureKind.SENTINEL_LOST:
            return (
                f"The command deleted a sentinel ({result.lost_sentinel}). Create it"
                " again, and keep the command from deleting it: without it, nbkp takes"
                " the endpoint for one that is not there, and skips its syncs"
            )
        case SyncFailureKind.CREDENTIAL:
            return (
                f"The credential '{result.missing_credential}' could not be retrieved,"
                " so nothing was run"
            )
        case SyncFailureKind.FLUSH:
            return (
                "The destination's disk did not keep all that was written to it:"
                f" {result.flush_error}. Check that the drive is still connected and"
                " healthy"
            )
        case SyncFailureKind.MKDIR:
            return f"Failed to create snapshot dir: {_step_failure(result)}"
        case SyncFailureKind.SNAPSHOT:
            return f"Snapshot failed: {_step_failure(result)}"
        case SyncFailureKind.SYMLINK:
            return f"Symlink update failed: {_step_failure(result)}"
        case SyncFailureKind.ORPHAN_CLEANUP:
            return f"Failed to remove an orphaned snapshot: {_step_failure(result)}"
        case SyncFailureKind.UPSTREAM_FAILED:
            return f"Cancelled: upstream sync '{result.cancelled_by}' failed"
        case SyncFailureKind.UPSTREAM_SKIPPED:
            return f"Cancelled: upstream sync '{result.cancelled_by}' skipped"
        case SyncFailureKind.UPSTREAM_DISABLED:
            return f"Cancelled: upstream sync '{result.cancelled_by}' is disabled"


def _step_failure(result: SyncResult) -> str:
    match result.snapshot_failure:
        case SnapshotFailure(latest=str() as latest) as failure:
            name = failure.path.rsplit("/", 1)[-1]
            return (
                f"{kebab(failure.op)} failed for {failure.path}: new snapshot {name}"
                f" would not be after the latest snapshot {latest};"
                " is the clock behind?"
            )
        case SnapshotFailure() as failure:
            return f"{kebab(failure.op)} failed for {failure.path}: {failure.stderr}"
        case None:
            return "unknown error"


_MIRRORS_SHOWN = 5


def sync_warning_message(warning: SyncWarning) -> str:
    """Render the sentence that says what went wrong without failing the sync."""
    match warning.kind:
        case SyncWarningKind.ORPHAN_CLEANUP:
            return f"Orphaned snapshot cleanup failed: {_snapshot_failure(warning)}"
        case SyncWarningKind.PRUNE:
            return f"Prune failed: {_snapshot_failure(warning)}"
        case SyncWarningKind.SNAPSHOT_DIR_CLEANUP:
            return (
                "Failed to remove snapshot dir after rsync failure:"
                f" {_snapshot_failure(warning)}"
            )
        case SyncWarningKind.VANISHED_FILES:
            return (
                "Some files vanished from the source during the transfer"
                f" (rsync exit code {warning.exit_code}); everything else was copied"
            )
        case SyncWarningKind.MIRROR_KEPT:
            return (
                "Kept the mirrors of repositories that the sync no longer mirrors:"
                f" {_some_mirrors(warning)}. Delete those you do not want any more"
            )
        case SyncWarningKind.LFS_NOT_INSTALLED:
            return (
                "Git LFS files are missing from the backup, as the host has no git-lfs."
                " Install it, or set lfs: false on the sync to do without them:"
                f" {_some_mirrors(warning)}"
            )
        case SyncWarningKind.LFS_FILES_GONE:
            return (
                "Some Git LFS files are no longer on the server, so the backup lacks"
                " them too, unless an older snapshot has them:"
                f" {_some_mirrors(warning)}"
            )
        case SyncWarningKind.DUMP_INCONSISTENT:
            return (
                "Some tables have no transactions (MyISAM or Aria), so a change made"
                " during the dump may be only half in it. Convert them to InnoDB in:"
                f" {', '.join(warning.databases or ())}"
            )
        case SyncWarningKind.NOT_PREVIEWED:
            return (
                "Not previewed: a dry run shows the command without running it, unless"
                " the sync has dry-run-args"
            )
        case SyncWarningKind.FOLDER_NOT_MARKED:
            return (
                "A run without --dry-run would skip this sync: its folder on the"
                " service is not marked for it. `nbkp syncs init` says why"
            )
        case SyncWarningKind.FOLDER_OVERLAP:
            example = (
                f"the filters of both let {warning.path!r} through, for example"
                if warning.other_path is None
                else f"{warning.path!r} and {warning.other_path!r}, for example, are"
                " one file where the storage ignores case or how accents are encoded"
            )
            return (
                f"This sync and {warning.other_sync} share a folder on the service, and"
                f" can delete or overwrite each other's files: {example}. The config"
                " allows it with unsafe-share-folder-with"
            )


def _some_mirrors(warning: SyncWarning) -> str:
    mirrors = warning.mirrors or ()
    shown = ", ".join(mirrors[:_MIRRORS_SHOWN])
    more = len(mirrors) - _MIRRORS_SHOWN
    return f"{shown}{f' and {more} more' if more > 0 else ''}"


def _snapshot_failure(warning: SyncWarning) -> str:
    step = kebab(warning.op) if warning.op is not None else "snapshot step"
    return f"{step} failed for {warning.path}: {warning.stderr}"


def sync_result_json(result: SyncResult) -> dict[str, object]:
    """
    Return a sync result for ``-o json``.

    The result's ``detail`` is its rendered failure (see :func:`sync_failure_message`),
    and each warning keeps its kind and facts, and gains its rendered ``message``.
    """
    return {
        **result.model_dump(),
        "detail": sync_failure_message(result),
        "warnings": [
            {
                **w.model_dump(exclude_none=True),
                "message": sync_warning_message(w),
            }
            for w in result.warnings
        ],
    }
