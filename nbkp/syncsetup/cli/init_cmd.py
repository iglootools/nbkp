"""The ``nbkp syncs init`` command."""

from typing import Annotated

import typer
from rich.console import Console

from nbkp.cliwiring.config import (
    load_config_or_exit,
    require_known_volumes,
    resolve_endpoints,
)
from nbkp.cliwiring.mount import managed_mount_or_exit
from nbkp.cliwiring.options import (
    CONFIG_OPTION,
    EXCLUDE_LOCATION_OPTION,
    LOCATION_OPTION,
    MOUNT_OPTION,
    NETWORK_OPTION,
    OUTPUT_OPTION,
    VOLUME_OPTION,
)
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.runtime import runtime_of
from nbkp.disks import format_volume_name
from nbkp.syncsetup.init import VolumeInit, init_failed, init_volumes, volumes_to_init
from nbkp.syncsetup.output import format_volume_init, volume_init_json
from nbkp.syncsetup.script import StepOutcome


def init_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    volume: VOLUME_OPTION = None,
    location: LOCATION_OPTION = None,
    *,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
    mount: MOUNT_OPTION = True,
    apply: Annotated[
        bool,
        typer.Option("--apply", help="Create what is missing, not only show it"),
    ] = False,
    allow_system_disk: Annotated[
        list[str] | None,
        typer.Option(
            "--allow-system-disk",
            metavar="VOLUME",
            help=(
                "This volume is meant to be on the disk of the system, and not on a"
                " drive that is not mounted. Repeat it for others"
            ),
        ),
    ] = None,
) -> None:
    """
    Prepare each volume for its syncs: marker files, folders and the snapshot layout.

    By itself, it mounts the drives and shows what is missing. With --apply, it creates
    it. It never changes nor deletes what is there, never creates a folder to back up,
    and writes nothing where a drive should be mounted and is not. It is safe to run
    again, also after it was stopped.

    Exits with code 1 when something is left that it cannot do. A drive that is not
    there is skipped.
    """
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, output)
    names = require_known_volumes(cfg, volume, output)
    on_system_disk = require_known_volumes(cfg, allow_system_disk, output)
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    slugs = volumes_to_init(cfg, names)
    with managed_mount_or_exit(
        # The drives of the others stay as they are.
        cfg.model_copy(update={"volumes": {s: cfg.volumes[s] for s in slugs}}),
        resolved,
        runtime=runtime,
        writes=apply,
        mount=mount,
        output_format=output,
    ) as session:
        mounted = {**cfg.volumes, **session.config.volumes}
        results = init_volumes(
            cfg.model_copy(update={"volumes": mounted}),
            resolved,
            slugs,
            apply=apply,
            system_disk=on_system_disk or (),
            run=runtime.run,
        )
        match output:
            case OutputFormat.JSON:
                echo_json([volume_init_json(result) for result in results])
            case OutputFormat.HUMAN:
                console = Console()
                for result in results:
                    name = format_volume_name(cfg.volumes[result.volume_slug])
                    console.print(format_volume_init(result, name), soft_wrap=True)
                if not results:
                    console.print("No sync uses these volumes.")
                elif _has_missing(results):
                    console.print("\nNothing was created. To do it, add --apply.")
        if init_failed(results):
            raise typer.Exit(1)


def _has_missing(results: list[VolumeInit]) -> bool:
    return any(
        step.outcome is StepOutcome.MISSING
        for result in results
        for step in result.steps
    )
