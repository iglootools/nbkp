"""The ``nbkp disks create-script`` command."""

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
from nbkp.cliwiring.scripts import (
    CLIPBOARD_OPTION,
    COPY_OPTION,
    HostScript,
    emit_scripts,
    require_one_way,
    scripts_json,
)
from nbkp.config import LOCAL_HOST_SLUG, SyncsFile
from nbkp.disks.cli.scripts import CHOOSE_WITH, host_scripts
from nbkp.disks.create import creation_scripts, plan_creation
from nbkp.disks.create_folders import plan_folder_creation
from nbkp.disks.create_on_mac import mac_creation_script, plan_mac_creation
from nbkp.disks.creation import CREATABLE, CreationKind
from nbkp.disks.output import creation_json, format_creation
from nbkp.disks.selection import format_volume_name

FILE_NAME = "nbkp-create-drives.sh"


def create_script_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    volume: VOLUME_OPTION = None,
    location: LOCATION_OPTION = None,
    *,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
    destroy_data: Annotated[
        list[str] | None,
        typer.Option(
            "--destroy-data",
            metavar="VOLUME",
            help=(
                "Let the script erase the disk of this volume, even when it holds"
                " something. Repeat it for others"
            ),
        ),
    ] = None,
    copy: COPY_OPTION = False,
    clipboard: CLIPBOARD_OPTION = False,
) -> None:
    """
    Write a script that creates the new volumes of the config.

    It partitions, encrypts and formats drives and disk images, and creates encrypted
    folders. nbkp only reads what is there, and says what the script would do.
    You run it: as root on Linux, and as yourself on a Mac.
    It ERASES each disk, after asking for the name of its drive, and refuses one that is
    not blank unless --destroy-data names its volume.

    The script is safe to run again: it leaves alone what is there already, and
    starts over what it was stopped in the middle of.

    Exits with code 1 when something that is still to be created cannot be.
    """
    require_one_way(copy=copy, clipboard=clipboard)
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, output, syncs=SyncsFile.IGNORED)
    names = require_known_volumes(cfg, volume, output)
    erasable = require_known_volumes(cfg, destroy_data, output)
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    linux = [
        *plan_creation(cfg, resolved, names, erasable or (), run=runtime.run),
        *plan_folder_creation(cfg, resolved, names, run=runtime.run),
    ]
    mac = plan_mac_creation(cfg, resolved, names, erasable or (), run=runtime.run)
    plan = [*linux, *mac]
    mac_script = mac_creation_script(cfg, resolved, mac)
    scripts = [
        *host_scripts(
            creation_scripts(cfg, resolved, linux, runtime.local_user()),
            cfg,
            resolved,
        ),
        *(
            [
                HostScript(
                    LOCAL_HOST_SLUG,
                    mac_script,
                    cfg.volumes[mac[0].volume_slug],
                    as_root=False,
                ),
            ]
            if mac_script is not None
            else []
        ),
    ]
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
                    "volumes": [creation_json(c) for c in plan],
                    "scripts": scripts_json(scripts, commands),
                },
            )
        case OutputFormat.HUMAN:
            # After the script, which can be long, and apart from it.
            console = Console(stderr=True)
            for creation in plan:
                a_volume = cfg.volumes[creation.volume_slug]
                console.print(
                    format_creation(creation, a_volume, format_volume_name(a_volume)),
                    soft_wrap=True,
                )
            if not plan:
                console.print("Nothing to create.")
    if any(c.kind not in {*CREATABLE, CreationKind.EXISTS} for c in plan):
        raise typer.Exit(1)
