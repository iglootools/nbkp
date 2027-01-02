"""The ``nbkp run`` command: preflight, then every active sync, with progress."""

from typing import Annotated

import typer

from nbkp.backup.cli.execution import RunCommandOptions, run_and_print
from nbkp.cliwiring.choices import kebab_choice
from nbkp.cliwiring.config import (
    load_config_files_or_exit,
    require_known_syncs,
    resolve_endpoints,
)
from nbkp.cliwiring.identity import exit_on_leftovers
from nbkp.cliwiring.options import (
    CONFIG_OPTION,
    DRY_RUN_OPTION,
    EXCLUDE_LOCATION_OPTION,
    LOCATION_OPTION,
    MOUNT_OPTION,
    NETWORK_OPTION,
    OUTPUT_OPTION,
    PRUNE_OPTION,
    SYNC_OPTION,
    UMOUNT_OPTION,
)
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.runtime import runtime_of
from nbkp.lockfile import LOCK_FILE
from nbkp.policy import Strictness
from nbkp.sync import ProgressMode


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
    prune: PRUNE_OPTION = True,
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

    The drives and folders have to be those of nbkp.lock, beside the config. What is
    new is added to it. What conflicts with it stops the syncs that use it: see `lock`.

    Supports dry-run, progress display, snapshot creation, and automatic pruning.
    """
    runtime = runtime_of(ctx)
    loaded = load_config_files_or_exit(runtime, config, output)
    cfg, lock_file = loaded.config, loaded.directory / LOCK_FILE
    only_syncs = require_known_syncs(cfg, sync, output)
    exit_on_leftovers(lock_file, cfg, output, only_warn=dry_run)
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    outcome = run_and_print(
        runtime,
        cfg,
        resolved,
        RunCommandOptions(
            config=config,
            lock_file=lock_file,
            output=output,
            dry_run=dry_run,
            only_syncs=(
                cfg.with_in_place_snapshots_of(only_syncs)
                if only_syncs is not None
                else None
            ),
            progress=progress,
            prune=prune,
            strictness=strictness,
            location=location,
            exclude_location=exclude_location,
            network=network,
            mount=mount,
            umount=umount,
        ),
    )
    if outcome.failed:
        raise typer.Exit(1)
