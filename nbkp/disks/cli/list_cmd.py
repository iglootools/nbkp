"""The ``nbkp disks list`` command."""

from typing import Annotated

import typer
from rich.console import Console

from nbkp.cliwiring.config import load_config_or_exit, resolve_endpoints
from nbkp.cliwiring.options import (
    CONFIG_OPTION,
    EXCLUDE_LOCATION_OPTION,
    LOCATION_OPTION,
    NETWORK_OPTION,
    OUTPUT_OPTION,
)
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.runtime import runtime_of
from nbkp.config import SyncsFile
from nbkp.disks.attached import attached_disks, with_hosts_as_volumes
from nbkp.disks.cli.common import choose_hosts, complete_hosts
from nbkp.disks.output import format_host_disks, host_disks_json


def list_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    host: Annotated[
        list[str] | None,
        typer.Option(
            "--host",
            help=(
                "SSH endpoint of the host, or localhost. Repeat it for others."
                " Default: this machine, and every host of the config"
            ),
            autocompletion=complete_hosts,
        ),
    ] = None,
    location: LOCATION_OPTION = None,
    *,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
) -> None:
    """
    List the disks that are plugged into each host, and what they hold.

    Each is shown by the name that `disks add` takes, with the volume of the config that
    is on it. It needs no volume in the config, only the SSH endpoint of another host.
    It changes nothing, and needs no root.

    Exits with code 1 when no host could be read.
    """
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, output, syncs=SyncsFile.IGNORED)
    chosen = choose_hosts(cfg, host, output, platform=runtime.platform)
    hosts = with_hosts_as_volumes(cfg, chosen)
    resolved = resolve_endpoints(
        hosts,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    found = attached_disks(hosts, chosen, resolved, run=runtime.run)
    match output:
        case OutputFormat.JSON:
            echo_json([host_disks_json(h, cfg) for h in found])
        case OutputFormat.HUMAN:
            console = Console()
            for a_host in found:
                console.print(format_host_disks(a_host, cfg), soft_wrap=True)
            if not found:
                console.print("No host in the config.")
    if found and all(h.problem is not None for h in found):
        raise typer.Exit(1)
