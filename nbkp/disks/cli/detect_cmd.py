"""The ``nbkp disks detect`` command."""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from nbkp.cliwiring.config import (
    load_config_files_or_exit,
    require_known_volumes,
    resolve_endpoints,
)
from nbkp.cliwiring.options import (
    CONFIG_OPTION,
    EXCLUDE_LOCATION_OPTION,
    LOCATION_OPTION,
    NETWORK_OPTION,
    OUTPUT_OPTION,
    VOLUME_OPTION,
)
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.runtime import runtime_of
from nbkp.config import SyncsFile, VolumeSlug
from nbkp.disks.configfile import DisksFileError
from nbkp.disks.detect import (
    Detection,
    detect_drives,
    write_detections,
)
from nbkp.disks.output import detection_json, format_detection, format_update
from nbkp.disks.selection import format_volume_name


def detect_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    volume: VOLUME_OPTION = None,
    location: LOCATION_OPTION = None,
    *,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
    write: Annotated[
        bool,
        typer.Option(
            "--write",
            help="Add them to the config file of each volume. The rest stays as it is",
        ),
    ] = False,
) -> None:
    """
    Read from each drive what the config leaves out: its UUID, its disk, its labels.

    A drive without a UUID there is looked for by the disk or the labels that it has
    under `drive`. It never changes a drive, and changes the config only with --write.

    Exits with code 1 when the UUID of a drive was not found.
    """
    runtime = runtime_of(ctx)
    loaded = load_config_files_or_exit(
        runtime,
        config,
        output,
        syncs=SyncsFile.IGNORED,
    )
    cfg = loaded.config
    names = require_known_volumes(cfg, volume, output)
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    detections = detect_drives(cfg, resolved, names, run=runtime.run)
    found = [d for d in detections if d.is_news]
    # Resolved, as the config is often a link into a repository of dotfiles.
    paths = {slug: path.resolve() for slug, path in loaded.volume_paths.items()}
    if write:
        _write_or_exit(found, paths, output)
    match output:
        case OutputFormat.JSON:
            echo_json(
                {
                    "volumes": [
                        detection_json(
                            d,
                            paths[d.volume_slug],
                            written=write and d.is_news,
                        )
                        for d in detections
                    ],
                },
            )
        case OutputFormat.HUMAN:
            console = Console()
            for detection in detections:
                name = format_volume_name(cfg.volumes[detection.volume_slug])
                console.print(format_detection(detection, name), soft_wrap=True)
            if not detections:
                console.print("The config describes every drive already.")
            elif found and write:
                console.print()
                _print_updates(found, paths)
            elif found:
                typer.echo("\nTo add them, add --write. It changes:")
                for path in dict.fromkeys(paths[d.volume_slug] for d in found):
                    typer.echo(f"  {path}")
    if any(d.lacks_uuid for d in detections):
        raise typer.Exit(1)


def _write_or_exit(
    found: Sequence[Detection],
    paths: Mapping[VolumeSlug, Path],
    output: OutputFormat,
) -> None:
    try:
        write_detections(found, paths)
    except DisksFileError as e:
        done = [d for d in found if paths[d.volume_slug] in e.written]
        match output:
            case OutputFormat.JSON:
                error = {
                    "reason": "write-failed",
                    "message": str(e),
                    "written": [str(path) for path in e.written],
                }
                echo_json({"error": error})
            case OutputFormat.HUMAN:
                _print_updates(done, paths)
                nothing = "" if done else "nothing was written. "
                typer.echo(f"Error: {nothing}{e}", err=True)
        raise typer.Exit(1) from e


def _print_updates(
    detections: Sequence[Detection],
    paths: Mapping[VolumeSlug, Path],
) -> None:
    console = Console()
    for detection in detections:
        line = format_update(detection, paths[detection.volume_slug])
        console.print(line, soft_wrap=True)
