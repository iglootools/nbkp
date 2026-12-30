"""The ``nbkp disks umount`` command."""

from functools import partial
from typing import Annotated

import typer
from rich.console import Console

from nbkp.cliwiring.config import (
    load_config_or_exit,
    require_known_volumes,
    resolve_endpoints,
)
from nbkp.cliwiring.invocation import Invocation, format_troubleshoot_hint
from nbkp.cliwiring.lock import run_lock_or_exit
from nbkp.cliwiring.mount_progress import LifecycleProgress, mount_display_names
from nbkp.cliwiring.options import (
    CONFIG_OPTION,
    EXCLUDE_LOCATION_OPTION,
    LOCATION_OPTION,
    NETWORK_OPTION,
    OUTPUT_OPTION,
    VOLUME_OPTION,
)
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.runtime import Runtime, runtime_of
from nbkp.config import Config, SyncsFile, VolumeSlug
from nbkp.disks.cli.common import print_plan, probe_and_show_status
from nbkp.disks.cli.hints import print_auth_hint
from nbkp.disks.mount_order import with_images_on_them
from nbkp.disks.mounting import find_mounted, umount_volumes
from nbkp.disks.plan import plan_lifecycle
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.results import UmountResult, any_failed
from nbkp.policy import Strictness
from nbkp.remote.endpoints import ResolvedEndpoints


def umount_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    volume: VOLUME_OPTION = None,
    location: LOCATION_OPTION = None,
    *,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            "-n",
            help=(
                "Report what would be unmounted and locked without changing"
                " anything (no udisksctl unmount/lock)."
            ),
        ),
    ] = False,
) -> None:
    """
    Umount and lock volumes.

    Umounts all volumes with mount config, or specific ones via --volume.
    The disk images on a drive are then unmounted before it.
    """
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, output, syncs=SyncsFile.IGNORED)
    named = require_known_volumes(cfg, volume, output)
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )

    mounted = find_mounted(cfg, resolved, run=runtime.run)
    names = with_images_on_them(mounted.volumes, named) if named is not None else None

    if dry_run:
        print_plan(
            plan_lifecycle(
                cfg,
                resolved,
                mounting=False,
                names=names,
                mounted=mounted,
                probe=partial(check_mount_status, run=runtime.run),
            ),
            mount_display_names(cfg),
            output,
        )
        return

    results = _umount_with_progress(
        cfg,
        resolved,
        output,
        runtime,
        names=names,
        mounted=mounted,
    )
    probe_and_show_status(
        cfg,
        resolved,
        output,
        names,
        umount_results=results,
        run=runtime.run,
    )
    invocation = Invocation.of(config, location, exclude_location, network)
    if output is OutputFormat.HUMAN:
        print_auth_hint(results, invocation)
    if any_failed(results):
        if output is OutputFormat.HUMAN:
            Console(stderr=True).print(
                format_troubleshoot_hint(invocation),
                soft_wrap=True,
            )
        raise typer.Exit(1)


def _umount_with_progress(
    cfg: Config,
    resolved: ResolvedEndpoints,
    output: OutputFormat,
    runtime: Runtime,
    *,
    names: list[VolumeSlug] | None,
    mounted: Config,
) -> list[UmountResult]:
    """Umount and lock, holding the run lock, with a progress bar for humans."""
    with run_lock_or_exit(runtime.run_lock, runtime.run_lock_path(), output):
        progress = LifecycleProgress.create(
            cfg,
            resolved,
            enabled=output is OutputFormat.HUMAN,
            names=names,
            credentials=False,
            mounting=False,
            # Unmounting is all this command does, so a host out of reach fails it.
            strictness=Strictness.IGNORE_NONE,
        )
        try:
            return umount_volumes(
                cfg,
                resolved,
                names=names,
                mounted=mounted,
                on_umount_start=progress.on_umount_start,
                on_umount_end=progress.on_umount_end,
                run=runtime.run,
            )
        finally:
            progress.stop_all()
