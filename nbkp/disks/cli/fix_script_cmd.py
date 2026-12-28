"""The ``nbkp disks fix-script`` command."""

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
from nbkp.cliwiring.scripts import (
    CLIPBOARD_OPTION,
    COPY_OPTION,
    emit_scripts,
    require_one_way,
    scripts_json,
)
from nbkp.config import SyncsFile
from nbkp.disks.check import check_drives, check_failed
from nbkp.disks.cli.scripts import CHOOSE_WITH, host_scripts
from nbkp.disks.fix import fix_scripts, not_fixable
from nbkp.disks.output import fix_json, format_fix
from nbkp.disks.selection import format_volume_name

FILE_NAME = "nbkp-fix-drives.sh"


def fix_script_cmd(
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
    Write a script that gives the drives the labels that the config says they have.

    nbkp only reads the drives, and says what the script would do. You run it, as root.
    It touches no data, and keeps a copy of each partition table and LUKS header that it
    changes. The label of an encrypted filesystem is inside, so mount the drive first.

    The script is safe to run again: it only changes the labels that differ.

    Exits with code 1 when something else than a label is wrong.
    """
    require_one_way(copy=copy, clipboard=clipboard)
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
    checks = check_drives(cfg, resolved, names, run=runtime.run)
    scripts = host_scripts(fix_scripts(cfg, resolved, checks), cfg, resolved)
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
            echo_json(
                {
                    "volumes": [fix_json(check) for check in checks],
                    "scripts": scripts_json(scripts, commands),
                },
            )
        case OutputFormat.HUMAN:
            # After the script, and apart from it.
            console = Console(stderr=True)
            for check in checks:
                name = format_volume_name(cfg.volumes[check.volume_slug])
                path = loaded.volume_paths[check.volume_slug]
                console.print(format_fix(check, name, path), soft_wrap=True)
            if not checks:
                console.print("No volumes found.")
    unreadable = check_failed([c for c in checks if not c.fields])
    if unreadable or any(not_fixable(check) for check in checks):
        raise typer.Exit(1)
