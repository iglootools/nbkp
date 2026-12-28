"""The ``nbkp disks detect`` command."""

from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from nbkp.cliwiring.config import (
    load_config_or_exit,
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
from nbkp.config import DISKS_FILE, SyncsFile
from nbkp.disks.detect import (
    Detection,
    DetectionKind,
    DetectionWriteError,
    detect_drives,
    write_detections,
)
from nbkp.disks.output import detection_json, format_detection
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
            help=f"Add the UUIDs to {DISKS_FILE}. The rest of it stays as it is",
        ),
    ] = False,
) -> None:
    """
    Find the UUID of each drive that has none in disks.yaml.

    It looks for the disk or the labels that the volume has under `drive`. It never
    changes a drive, and changes disks.yaml only with --write.

    Exits with code 1 when a drive was not found.
    """
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, output, syncs=SyncsFile.IGNORED)
    require_known_volumes(cfg, volume, output)
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    detections = detect_drives(cfg, resolved, volume, run=runtime.run)
    found = [d for d in detections if d.kind is DetectionKind.FOUND]
    written = (
        _write_or_exit(runtime.find_config_dir(config), found, output)
        if write and found
        else None
    )
    match output:
        case OutputFormat.JSON:
            echo_json(
                {
                    "volumes": [detection_json(d) for d in detections],
                    "written": str(written) if written is not None else None,
                },
            )
        case OutputFormat.HUMAN:
            console = Console()
            for detection in detections:
                name = format_volume_name(cfg.volumes[detection.volume_slug])
                console.print(format_detection(detection, name), soft_wrap=True)
            if not detections:
                console.print("Every drive has its UUID in the config already.")
            elif written is not None:
                typer.echo(f"\nWritten to {written}.")
            elif found:
                console.print(f"\nTo add them to {DISKS_FILE}, add --write.")
    if len(found) < len(detections):
        raise typer.Exit(1)


def _write_or_exit(
    directory: Path,
    found: Sequence[Detection],
    output: OutputFormat,
) -> Path:
    try:
        return write_detections(directory, found)
    except DetectionWriteError as e:
        match output:
            case OutputFormat.JSON:
                echo_json({"error": {"reason": "write-failed", "message": str(e)}})
            case OutputFormat.HUMAN:
                typer.echo(f"Error: nothing was written. {e}", err=True)
        raise typer.Exit(1) from e
