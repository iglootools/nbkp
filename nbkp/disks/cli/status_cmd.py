"""The ``nbkp disks status`` command."""

from collections.abc import Sequence
from typing import Annotated

import typer
from rich.console import Console
from rich.text import Text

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
from nbkp.config import Config, SyncsFile, VolumeSlug
from nbkp.disks import VolumeStatus
from nbkp.disks.attached import (
    HostDisks,
    attached_disks,
    hosts_still_to_read,
    volumes_on_hosts,
    with_hosts_as_volumes,
)
from nbkp.disks.cli.common import (
    choose_hosts,
    complete_hosts,
    print_volume_statuses,
    probe_with_progress,
)
from nbkp.disks.output import (
    format_unread_host,
    format_unused_disks,
    host_disks_json,
    volume_status_json,
)


def status_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    volume: VOLUME_OPTION = None,
    location: LOCATION_OPTION = None,
    *,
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
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
) -> None:
    """
    Show the volumes of the config, then the disks that are not in it.

    Each volume is shown with whether its drive or disk image is there, unlocked and
    mounted. The disks that are plugged into each host and that no volume uses follow,
    by the name that `disks add` takes. With --volume, only the volumes are shown.

    It changes nothing, and needs no root. A host without volumes only needs its SSH
    endpoint in the config.
    """
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, output, syncs=SyncsFile.IGNORED)
    engines = choose_hosts(cfg, host, output, platform=runtime.platform)
    names = _volumes_to_show(
        cfg,
        require_known_volumes(cfg, volume, output),
        volumes_on_hosts(cfg, engines) if host is not None else None,
    )
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    statuses = probe_with_progress(cfg, resolved, names, output, runtime.run)
    to_read = (
        {}
        if volume is not None
        else hosts_still_to_read(engines, cfg, resolved, statuses)
    )
    hosts = with_hosts_as_volumes(cfg, to_read)
    found = attached_disks(
        hosts,
        to_read,
        resolve_endpoints(
            hosts,
            location,
            exclude_location,
            network,
            output,
            ssh_config_path=runtime.ssh_config_path(),
        ),
        run=runtime.run,
    )
    match output:
        case OutputFormat.JSON:
            echo_json(
                {
                    "volumes": [volume_status_json(status) for status in statuses],
                    "hosts": [host_disks_json(h, cfg) for h in found],
                },
            )
        case OutputFormat.HUMAN:
            _print_status(cfg, statuses, found)


def _volumes_to_show(
    cfg: Config,
    named: Sequence[VolumeSlug] | None,
    on_hosts: Sequence[VolumeSlug] | None,
) -> list[VolumeSlug] | None:
    """Return the volumes that both options leave, ``None`` for all of them."""
    return (
        [
            slug
            for slug in cfg.volumes
            if (named is None or slug in named)
            and (on_hosts is None or slug in on_hosts)
        ]
        if named is not None or on_hosts is not None
        else None
    )


def _print_status(
    cfg: Config,
    statuses: Sequence[VolumeStatus],
    found: Sequence[HostDisks],
) -> None:
    print_volume_statuses(cfg, statuses, OutputFormat.HUMAN)
    _print_section(
        "Disks that no volume of the config uses:",
        [format_unused_disks(host, cfg) for host in found],
    )
    _print_section(
        "Hosts whose disks could not be read:",
        [format_unread_host(host) for host in found],
    )


def _print_section(title: str, entries: Sequence[Text | None]) -> None:
    """Print *entries* under *title*, and nothing when there is none."""
    shown = [entry for entry in entries if entry is not None]
    if shown:
        console = Console()
        console.print(f"\n{title}")
        for entry in shown:
            console.print(entry, soft_wrap=True)
