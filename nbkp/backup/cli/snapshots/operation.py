"""
The flow ``snapshots show`` and ``snapshots prune`` share.

Load the config, take the run lock and mount what needs mounting, run
preflight, apply the command's operation to the sync statuses, print the
results, and exit 1 on an error, pointing at ``preflight troubleshoot`` when
preflight caused it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import typer
from rich.console import Console

from nbkp.backup.snapshots_disposition import failed_in_preflight, has_errors
from nbkp.backup.snapshots_models import PruneResult, ShowResult
from nbkp.cliwiring.config import (
    load_config_files_or_exit,
    require_known_syncs,
    resolve_endpoints,
)
from nbkp.cliwiring.identity import exit_on_leftovers
from nbkp.cliwiring.invocation import Invocation, format_troubleshoot_hint
from nbkp.cliwiring.mount import managed_mount_or_exit
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.preflight import check_all_with_progress
from nbkp.cliwiring.runtime import runtime_of
from nbkp.config import Config, SyncSlug, UmountPolicy
from nbkp.lockfile import LOCK_FILE, read_lock_file
from nbkp.policy import Strictness
from nbkp.preflight import SyncStatus
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import NetworkType, ResolvedEndpoints


@dataclass(frozen=True)
class SnapshotCommandOptions:
    """The options ``snapshots show`` and ``prune`` both take."""

    config: Path | None
    sync: list[str] | None
    output: OutputFormat
    strictness: Strictness
    location: list[str] | None
    exclude_location: list[str] | None
    network: NetworkType | None
    mount: bool
    umount: UmountPolicy | None


type SnapshotOperationFn[R: ShowResult | PruneResult] = Callable[
    [
        Config,
        dict[SyncSlug, SyncStatus],
        list[SyncSlug] | None,
        ResolvedEndpoints,
        VolumeCommandRunner,
    ],
    list[R],
]


def run_snapshot_operation_or_exit[R: ShowResult | PruneResult](
    ctx: typer.Context,
    options: SnapshotCommandOptions,
    operation_fn: SnapshotOperationFn[R],
    print_fn: Callable[[list[R]], None],
    *,
    writes: bool,
) -> None:
    """
    Run *operation_fn* on the preflight statuses and print with *print_fn*.

    *writes* says whether *operation_fn* deletes snapshots; the command then
    holds the run lock even when it neither mounts nor umounts.
    """
    runtime = runtime_of(ctx)
    output = options.output
    loaded = load_config_files_or_exit(runtime, options.config, output)
    cfg, lock_file = loaded.config, loaded.directory / LOCK_FILE
    if writes:
        exit_on_leftovers(lock_file, cfg, output, only_warn=True)
    only_syncs = require_known_syncs(cfg, options.sync, output)
    resolved = resolve_endpoints(
        cfg,
        options.location,
        options.exclude_location,
        options.network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    with managed_mount_or_exit(
        cfg,
        resolved,
        runtime=runtime,
        writes=writes,
        mount=options.mount,
        umount=options.umount,
        output_format=output,
        strictness=options.strictness,
    ) as session:
        cfg = session.config
        preflight = check_all_with_progress(
            cfg,
            use_progress=output is OutputFormat.HUMAN,
            # Their snapshots are where a sync reads, so it is checked along with them.
            only_syncs=(
                cfg.with_in_place_snapshots_of(only_syncs)
                if only_syncs is not None
                else None
            ),
            resolved_endpoints=resolved,
            mount_observations=dict(session.observations),
            strictness=options.strictness,
            exclude_locations=options.exclude_location or [],
            with_services=False,
            # To look at the snapshots of another drive does no harm.
            lock=read_lock_file(lock_file) if writes else None,
            runtime=runtime,
        )
        results = operation_fn(
            cfg,
            preflight.sync_statuses,
            only_syncs,
            resolved,
            runtime.run,
        )
        print_fn(results)
        if has_errors(results):
            if output is OutputFormat.HUMAN and failed_in_preflight(
                results,
                preflight.sync_statuses,
            ):
                _print_troubleshoot_hint(options)
            raise typer.Exit(1)


def _print_troubleshoot_hint(options: SnapshotCommandOptions) -> None:
    Console(stderr=True).print(
        format_troubleshoot_hint(
            Invocation.of(
                options.config,
                options.location,
                options.exclude_location,
                options.network,
                strictness=options.strictness,
                mount=options.mount,
            ),
        ),
        soft_wrap=True,
    )
