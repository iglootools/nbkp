"""The ``nbkp disks compact`` command."""

import typer
from rich.console import Console

from nbkp.cliwiring.config import (
    load_config_or_exit,
    require_known,
    require_known_volumes,
)
from nbkp.cliwiring.lock import run_lock_or_exit
from nbkp.cliwiring.mount import hiding_progress, lifecycle_session
from nbkp.cliwiring.options import (
    CONFIG_OPTION,
    DRY_RUN_OPTION,
    OUTPUT_OPTION,
    VOLUME_OPTION,
)
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.progress import StepProgressBar
from nbkp.cliwiring.runtime import Runtime, runtime_of
from nbkp.config import Config, SyncsFile
from nbkp.disks.compacting import (
    CompactTarget,
    VolumeCompaction,
    compact_images,
    disk_image_volumes,
    find_compact_targets,
    plan_compactions,
)
from nbkp.disks.output import (
    compaction_detail,
    compaction_severity,
    compactions_json,
    format_planned_compaction,
)
from nbkp.theme import dry_run_labeled


def compact_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    volume: VOLUME_OPTION = None,
    *,
    dry_run: DRY_RUN_OPTION = False,
) -> None:
    """
    Compact disk images, to free the space of deleted files.

    Compacts every .sparsebundle and .sparseimage of the config, or those of the
    volumes given with --volume, on macOS. An image that is in use is left alone, and
    the command then exits 1.
    """
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, output, syncs=SyncsFile.IGNORED)
    names = require_known_volumes(cfg, volume, output)
    held = disk_image_volumes(cfg)
    others = [name for name in names or [] if name not in held]
    require_known("disk image volume", others, held, output)
    targets = find_compact_targets(cfg, names)
    compactions = (
        plan_compactions(targets, run=runtime.run)
        if dry_run
        else _compact_with_progress(cfg, targets, output, runtime)
    )
    _print_compactions(compactions, output, dry_run=dry_run)
    if any(not c.result.success for c in compactions):
        raise typer.Exit(1)


def _compact_with_progress(
    cfg: Config,
    targets: list[CompactTarget],
    output: OutputFormat,
    runtime: Runtime,
) -> list[VolumeCompaction]:
    """Compact under the run lock, so that no other nbkp attaches one meanwhile."""
    bar = StepProgressBar(len(targets))
    shown = output is OutputFormat.HUMAN

    def on_end(compaction: VolumeCompaction) -> None:
        bar.on_end(
            f"compact {compaction.volume_slug}",
            compaction_severity(compaction),
            compaction_detail(compaction),
        )

    with (
        run_lock_or_exit(runtime.run_lock, runtime.run_lock_path(), output),
        bar,
        lifecycle_session(
            cfg,
            {},
            runtime=hiding_progress(runtime, bar.hidden),
            enabled=False,
        ) as (passphrase_fn, _),
    ):
        return compact_images(
            targets,
            passphrase_fn,
            on_start=lambda slug: (
                bar.on_start(f"Compacting {slug}...") if shown else None
            ),
            on_end=on_end,
            run=runtime.run,
        )


def _print_compactions(
    compactions: list[VolumeCompaction],
    output: OutputFormat,
    *,
    dry_run: bool,
) -> None:
    """Print the JSON, or for a human what the progress bar has not shown."""
    match output:
        case OutputFormat.JSON if dry_run:
            echo_json({"dry_run": True, "volumes": compactions_json(compactions)})
        case OutputFormat.JSON:
            echo_json(compactions_json(compactions))
        case OutputFormat.HUMAN if not compactions:
            nothing = "No disk images to compact."
            Console().print(dry_run_labeled(nothing) if dry_run else nothing)
        case OutputFormat.HUMAN if dry_run:
            for compaction in compactions:
                Console().print(format_planned_compaction(compaction))
        case OutputFormat.HUMAN:
            pass
