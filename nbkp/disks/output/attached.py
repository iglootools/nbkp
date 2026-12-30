"""Render the disks that are plugged into each host, as text and JSON."""

from dataclasses import asdict

from rich.text import Text

from nbkp.config import Config
from nbkp.disks.attached import HostDisks, unused_disks, volumes_with
from nbkp.disks.output.check import describe_problem
from nbkp.mountengine.attached import AttachedDisk
from nbkp.mountengine.comparison import BlockDevice
from nbkp.policy import Severity
from nbkp.theme import severity_style, severity_symbol

_BY_ID = "/dev/disk/by-id/"


def format_unused_disks(host: HostDisks, config: Config) -> Text | None:
    """
    Return the lines of one host: each disk that no volume uses, and what it holds.

    ``None`` when it could not be read.
    """
    disks = unused_disks(host, config)
    lines = [line for disk in disks for line in _disk(disk, config)]
    return (
        Text("\n").join([_host_name(host), *(lines or [Text("  none", "dim")])])
        if host.problem is None
        else None
    )


def format_unread_host(host: HostDisks) -> Text | None:
    """Return why the disks of one host could not be read, ``None`` when they were."""
    error = Severity.ERROR
    return (
        Text.assemble(
            (severity_symbol(error), severity_style(error)),
            " ",
            _host_name(host),
            f" ({describe_problem(host.problem)})",
        )
        if host.problem is not None
        else None
    )


def _host_name(host: HostDisks) -> Text:
    return Text(", ".join(host.names), "bold")


def host_disks_json(host: HostDisks, config: Config) -> dict[str, object]:
    """Return the ``-o json`` entry of one host."""
    return {
        "hosts": host.names,
        "problem": asdict(host.problem) if host.problem is not None else None,
        "disks": [
            {
                "path": disk.device.path,
                "links": disk.links,
                "size": disk.device.size,
                "model": disk.device.model,
                "holds_system": disk.holds_system,
                "contents": [
                    {**asdict(device), "volumes": volumes_with(device, config)}
                    for device in disk.contents
                ],
            }
            for disk in host.disks
        ],
    }


def _disk(disk: AttachedDisk, config: Config) -> list[Text]:
    device = disk.device
    link = disk.links[0].removeprefix(_BY_ID) if disk.links else device.path
    facts = [
        *([device.path] if disk.links else []),
        human_size(device.size or 0),
        *([device.model.strip()] if device.model is not None else []),
    ]
    held = [_content(d, config) for d in disk.contents]
    return [
        Text.assemble("  ", (link, "cyan"), f" ({', '.join(facts)})"),
        *([Text("    the system of this host", "dim")] if disk.holds_system else held),
        *([] if held else [Text("    nothing that nbkp recognizes", "dim")]),
    ]


def _content(device: BlockDevice, config: Config) -> Text:
    says = [
        device.filesystem or "not recognized",
        *(["encrypted"] if device.encrypted else []),
        *([f"label {device.label}"] if device.label is not None else []),
        *(
            [f"partition {device.partition_label}"]
            if device.partition_label is not None
            else []
        ),
    ]
    volumes = volumes_with(device, config)
    return Text.assemble(
        f"    {device.path}: {', '.join(says)}",
        (f" → {', '.join(volumes)}" if volumes else "", "green"),
    )


def human_size(size: int) -> str:
    """Return *size*, in bytes, as the one on the box of a disk."""
    units = ["B", "kB", "MB", "GB", "TB"]
    power = min(max(len(str(size)) - 1, 0) // 3, len(units) - 1)
    return f"{size / 1000**power:.3g} {units[power]}"
