"""The ``nbkp snapshots create`` command: take in-place snapshots, and no more."""

from typing import Annotated

import typer
from rich.console import Console

from nbkp.backup.cli.execution import RunCommandOptions, run_and_print
from nbkp.cliwiring.config import (
    load_config_files_or_exit,
    require_known,
    resolve_endpoints,
)
from nbkp.cliwiring.errors import NoInPlaceSnapshotsError, exit_on_error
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
    UMOUNT_OPTION,
)
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.runtime import runtime_of
from nbkp.lockfile import LOCK_FILE
from nbkp.policy import Strictness
from nbkp.sync import SyncOutcome


def create_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    *,
    endpoint: Annotated[
        list[str] | None,
        typer.Option(
            "--endpoint",
            "-e",
            help=(
                "Sync endpoint(s) to take a snapshot of; one that cannot be is an"
                " error. Default: every one with `in-place-snapshots`, less those that"
                " are away"
            ),
        ),
    ] = None,
    dry_run: DRY_RUN_OPTION = False,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    prune: PRUNE_OPTION = True,
    location: LOCATION_OPTION = None,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
    mount: MOUNT_OPTION = True,
    umount: UMOUNT_OPTION = None,
) -> None:
    """
    Take in-place snapshots now, without a backup.

    For use before doing something risky with the data. `run` takes the same snapshots
    before it copies a folder further. They are on the drive of the folder, so they are
    no backup, and pruning removes them like any other.
    """
    runtime = runtime_of(ctx)
    loaded = load_config_files_or_exit(runtime, config, output)
    cfg, lock_file = loaded.config, loaded.directory / LOCK_FILE
    known = [snapshots.slug for snapshots in cfg.snapshotted_endpoints()]
    if not known:
        exit_on_error(NoInPlaceSnapshotsError(), output)
    require_known(
        "endpoint",
        [name for name in endpoint or [] if name not in known],
        known,
        output,
    )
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
        cfg.only_in_place_snapshots(
            [slug for slug in known if endpoint is None or slug in endpoint],
        ),
        resolved,
        RunCommandOptions(
            config=config,
            lock_file=lock_file,
            output=output,
            dry_run=dry_run,
            only_syncs=None,
            progress=None,
            prune=prune,
            # Who names a sync endpoint counts on its snapshot before going on.
            strictness=(
                Strictness.IGNORE_NONE
                if endpoint is not None
                else Strictness.IGNORE_INACTIVE
            ),
            location=location,
            exclude_location=exclude_location,
            network=network,
            mount=mount,
            umount=umount,
        ),
    )
    if outcome.failed:
        raise typer.Exit(1)
    if not any(r.outcome is SyncOutcome.SUCCESS for r in outcome.pipeline.results):
        if output is OutputFormat.HUMAN:
            Console(stderr=True).print("No snapshot was taken: every folder is away.")
        raise typer.Exit(1)
