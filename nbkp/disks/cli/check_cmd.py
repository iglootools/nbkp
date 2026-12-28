"""The ``nbkp disks check`` command."""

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
from nbkp.config import SyncsFile
from nbkp.disks.check import check_drives, check_failed
from nbkp.disks.output import drive_check_json, format_drive_check
from nbkp.disks.selection import format_volume_name


def check_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    volume: VOLUME_OPTION = None,
    location: LOCATION_OPTION = None,
    *,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
) -> None:
    """
    Check that each drive is what the config says. Changes nothing, and needs no sudo.

    Exits with code 1 when one is not. A drive or a host that is not there, and what
    is inside a locked drive, are reported as not checked.
    """
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, output, syncs=SyncsFile.IGNORED)
    names = require_known_volumes(cfg, volume, output)
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    checks = check_drives(cfg, resolved, names, run=runtime.run)
    match output:
        case OutputFormat.JSON:
            echo_json([drive_check_json(check) for check in checks])
        case OutputFormat.HUMAN:
            console = Console()
            for check in checks:
                name = format_volume_name(cfg.volumes[check.volume_slug])
                console.print(format_drive_check(check, name), soft_wrap=True)
            if not checks:
                console.print("No volumes found.")
    if check_failed(checks):
        raise typer.Exit(1)
