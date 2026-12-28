"""The ``nbkp disks check-script`` command."""

import typer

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
from nbkp.cliwiring.scripts import (
    CLIPBOARD_OPTION,
    COPY_OPTION,
    emit_scripts,
    require_one_way,
    scripts_json,
)
from nbkp.config import SyncsFile
from nbkp.disks.check import check_scripts
from nbkp.disks.cli.scripts import CHOOSE_WITH, host_scripts

FILE_NAME = "nbkp-check-drives.sh"


def check_script_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    volume: VOLUME_OPTION = None,
    location: LOCATION_OPTION = None,
    *,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
    copy: COPY_OPTION = False,
    clipboard: CLIPBOARD_OPTION = False,
) -> None:
    """
    Write a script that makes the checks of 'nbkp disks check', without nbkp.

    It is a second opinion. nbkp checks nothing here: you run the script, on the host of
    the drives. It takes only standard tools, and works without root, but only as root
    does it read the drives themselves. It changes nothing, so it is safe to run again.
    """
    require_one_way(copy=copy, clipboard=clipboard)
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
    scripts = host_scripts(check_scripts(cfg, resolved, names), cfg, resolved)
    commands = emit_scripts(
        scripts,
        FILE_NAME,
        resolved,
        copy=copy,
        clipboard=clipboard,
        choose_with=CHOOSE_WITH,
        runtime=runtime,
        output=output,
    )
    match output:
        case OutputFormat.JSON:
            echo_json(scripts_json(scripts, commands))
        case OutputFormat.HUMAN if not scripts:
            typer.echo("No drives to check.", err=True)
        case OutputFormat.HUMAN:
            pass
