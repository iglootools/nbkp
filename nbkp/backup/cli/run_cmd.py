"""The ``nbkp run`` command: preflight, then every active sync, with progress."""

from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from types import TracebackType
from typing import Annotated, Self, override

import typer
from rich.console import Console
from rich.status import Status
from rich.text import Text

from nbkp.backup.output.pipeline import abort_message, build_results_panel, run_json
from nbkp.backup.pipeline import RunObserver, RunOutcome, run_backup
from nbkp.cliwiring.choices import kebab_choice
from nbkp.cliwiring.config import (
    load_config_or_exit,
    require_known_syncs,
    resolve_endpoints,
)
from nbkp.cliwiring.errors import exit_on_error
from nbkp.cliwiring.invocation import Invocation
from nbkp.cliwiring.mount import (
    MountProgressObserver,
    format_umount_failures,
    hiding_progress,
    print_umount_failures,
)
from nbkp.cliwiring.mount_progress import LifecycleProgress, mount_display_names
from nbkp.cliwiring.options import (
    CONFIG_OPTION,
    DRY_RUN_OPTION,
    EXCLUDE_LOCATION_OPTION,
    LOCATION_OPTION,
    MOUNT_OPTION,
    NETWORK_OPTION,
    OUTPUT_OPTION,
    SYNC_OPTION,
    UMOUNT_OPTION,
)
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.preflight import end_check_step, start_check_step
from nbkp.cliwiring.progress import StepProgressBar
from nbkp.cliwiring.runtime import runtime_of
from nbkp.config import Config, SyncSlug, VolumeSlug
from nbkp.disks import MountObservation, UmountResult
from nbkp.policy import Strictness
from nbkp.preflight import (
    PreflightErrorKind,
    PreflightResult,
    check_step_count,
)
from nbkp.preflight.output import format_human_check
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.runlock import RunLockError
from nbkp.sync import ProgressMode, RunOptions, SyncResult, result_severity
from nbkp.theme import severity_style, severity_symbol


def run_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    *,
    dry_run: DRY_RUN_OPTION = False,
    sync: SYNC_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    progress: Annotated[
        ProgressMode | None,
        typer.Option(
            "--progress",
            "-p",
            **kebab_choice(ProgressMode),
            help=("Progress mode: none, overall, per-file, or full"),
        ),
    ] = None,
    prune: Annotated[
        bool,
        typer.Option(
            "--prune/--no-prune",
            help="Prune old snapshots after sync",
        ),
    ] = True,
    strictness: Annotated[
        Strictness,
        typer.Option(
            "--strictness",
            "-S",
            **kebab_choice(Strictness),
            show_default=False,
            help=(
                "How to handle preflight errors:"
                " ignore-none (all errors fatal),"
                " ignore-inactive (skip expected-inactive, default)"
            ),
        ),
    ] = Strictness.IGNORE_INACTIVE,
    location: LOCATION_OPTION = None,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
    mount: MOUNT_OPTION = True,
    umount: UMOUNT_OPTION = None,
) -> None:
    """
    Execute all active syncs in dependency order.

    Supports dry-run, progress display, snapshot creation, and automatic pruning.
    """
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, output)
    only_syncs = require_known_syncs(cfg, sync, output)
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    invocation = Invocation.of(
        config,
        location,
        exclude_location,
        network,
        strictness=strictness,
        mount=mount,
    )
    # It cannot narrow to the run's --sync selection, which troubleshoot
    # does not take.
    hint = invocation.troubleshoot_command()
    human = output is OutputFormat.HUMAN
    display = _RunDisplay(
        LifecycleProgress.create(cfg, resolved, enabled=human, strictness=strictness),
        resolved,
        exclude_location or [],
        only_syncs,
        progress,
        human=human,
        strictness=strictness,
        invocation=invocation,
    )
    options = RunOptions(
        clock=runtime.clock,
        platform=runtime.platform,
        strictness=strictness,
        dry_run=dry_run,
        only_syncs=only_syncs,
        progress=progress,
        prune=prune,
        resolved_endpoints=resolved,
        rsync=runtime.rsync,
        run_command=runtime.run,
    )
    with display:
        try:
            outcome = run_backup(
                cfg,
                options,
                hiding_progress(runtime, display.hidden),
                display,
                mount=mount,
                umount=umount,
                exclude_locations=exclude_location or [],
            )
        except RunLockError as e:
            exit_on_error(e, output, only_mounting=dry_run)
        except BaseException:
            # The run failed (or was interrupted) and exits with its own
            # error, but a drive left mounted or unlocked must still be
            # reported: with -o json no progress line has shown it.
            print_umount_failures(
                display.umount_results,
                mount_display_names(cfg),
                strictness,
            )
            raise
    _print_outcome(outcome, resolved, output, strictness, dry_run=dry_run, hint=hint)
    if outcome.failed:
        raise typer.Exit(1)


class _RunDisplay(MountProgressObserver, RunObserver):
    """
    Live display of a run: the mount session's bars, then preflight's and the syncs'.

    Mutable by necessity: it owns the check progress bar and the sync spinner, which
    the hooks start and stop as the run advances, and it collects the umount
    results, which are reported even when the run raises. Used as a context manager,
    which stops every bar however the run ends. Draws nothing but the hidden mount
    bars when not *human* (JSON output).
    """

    def __init__(
        self,
        lifecycle: LifecycleProgress,
        resolved: ResolvedEndpoints,
        exclude_locations: list[str],
        only_syncs: list[SyncSlug] | None,
        progress: ProgressMode | None,
        *,
        human: bool,
        strictness: Strictness,
        invocation: Invocation,
    ) -> None:
        """Show the bars on the console when *human*."""
        super().__init__(lifecycle, show_status=human)
        self._resolved = resolved
        self._exclude_locations = exclude_locations
        self._only_syncs = only_syncs
        self._human = human
        self._strictness = strictness
        self._invocation = invocation
        self._use_spinner = progress in (None, ProgressMode.NONE)
        self._console = Console()
        self._check_bar: StepProgressBar | None = None
        self._spinner: Status | None = None
        self.umount_results: list[UmountResult] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        # A phase that raised leaves its bar or spinner running, and its
        # refresh thread would keep redrawing over the traceback.
        self.progress.stop_all()
        if self._check_bar is not None:
            self._check_bar.stop()
        self._stop_spinner()

    @contextmanager
    def hidden(self) -> Generator[None]:
        """Take the bars and the spinner off screen for the block, as a prompt needs."""
        spinner = self._spinner
        if spinner is not None:
            spinner.stop()
        try:
            with self.progress.hidden():
                yield
        finally:
            if spinner is not None:
                spinner.start()

    def _stop_spinner(self) -> None:
        if self._spinner is not None:
            self._spinner.stop()
            self._spinner = None

    @override
    def on_mounted(
        self,
        config: Config,
        observations: Mapping[VolumeSlug, MountObservation],
    ) -> None:
        super().on_mounted(config, observations)
        if not self._human:
            return
        total = check_step_count(
            config,
            resolved_endpoints=self._resolved,
            only_syncs=self._only_syncs,
            exclude_locations=self._exclude_locations,
        )
        self._check_bar = StepProgressBar(total) if total > 0 else None

    @override
    def on_umount_end(self, slug: VolumeSlug, result: UmountResult) -> None:
        self.umount_results.append(result)
        super().on_umount_end(slug, result)

    @override
    def on_check_start(self, label: str) -> None:
        if self._check_bar is not None:
            start_check_step(self._check_bar, label)

    @override
    def on_check_end(self, label: str, errors: Sequence[PreflightErrorKind]) -> None:
        if self._check_bar is not None:
            end_check_step(self._check_bar, label, errors, self._strictness)

    @override
    def on_checks_done(self, config: Config, preflight: PreflightResult) -> None:
        if self._check_bar is not None:
            self._check_bar.stop()
        if not self._human:
            return
        self._console.print(
            format_human_check(
                preflight.ssh_endpoint_statuses,
                preflight.volume_statuses,
                preflight.sync_statuses,
                config,
                resolved_endpoints=self._resolved,
                strictness=self._strictness,
                invocation=self._invocation,
            ),
        )

    @override
    def on_sync_output(self, chunk: str) -> None:
        if self._human and not self._use_spinner:
            typer.echo(chunk, nl=False)

    @override
    def on_sync_start(self, slug: SyncSlug) -> None:
        if not self._human:
            return
        if self._use_spinner:
            self._spinner = self._console.status(Text(f"Syncing {slug}..."))
            self._spinner.start()
        else:
            self._console.print(Text(f"Syncing {slug}..."))

    @override
    def on_sync_end(self, slug: SyncSlug, result: SyncResult) -> None:
        self._stop_spinner()
        if not self._human:
            return
        severity = result_severity(result, self._strictness)
        self._console.print(
            Text.assemble(
                (severity_symbol(severity), severity_style(severity)),
                f" {slug}",
            ),
        )


def _print_outcome(
    outcome: RunOutcome,
    resolved: ResolvedEndpoints,
    output: OutputFormat,
    strictness: Strictness,
    *,
    dry_run: bool,
    hint: str,
) -> None:
    pipeline = outcome.pipeline
    match (output, pipeline.has_preflight_errors):
        case (OutputFormat.JSON, aborted):
            echo_json(
                run_json(
                    pipeline,
                    hint if aborted else None,
                    outcome.umount_results,
                    dry_run=dry_run,
                ),
            )
        case (OutputFormat.HUMAN, True):
            Console(stderr=True).print(abort_message(pipeline, strictness, hint))
        case (OutputFormat.HUMAN, False):
            Console().print(
                build_results_panel(
                    pipeline,
                    outcome.config,
                    resolved,
                    strictness,
                    dry_run=dry_run,
                ),
            )
    if output is OutputFormat.HUMAN:
        Console(stderr=True).print(
            format_umount_failures(
                outcome.umount_results,
                mount_display_names(outcome.config),
                strictness,
            ),
        )
