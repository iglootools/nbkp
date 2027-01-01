"""The ``nbkp disks add`` command."""

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal, NoReturn, get_args
from uuid import uuid4

import typer
import yaml
from pydantic import TypeAdapter, ValidationError

from nbkp.cliwiring.config import (
    load_config_files_or_exit,
    resolve_endpoints,
)
from nbkp.cliwiring.options import CONFIG_OPTION, OUTPUT_OPTION
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.runtime import Runtime, runtime_of
from nbkp.config import (
    DISKS_FILE,
    FRAGMENT_DIRS,
    SLUG_RULE,
    Config,
    SshEndpointSlug,
    SyncsFile,
    VolumeSlug,
)
from nbkp.disks.add import (
    NewDrive,
    describe_disk,
    volume_entry,
    volume_path,
    write_volume,
)
from nbkp.disks.attached import attached_disks, with_hosts_as_volumes
from nbkp.disks.cli.common import choose_hosts, complete_hosts
from nbkp.disks.configfile import DisksFileError
from nbkp.disks.output import (
    addition_json,
    describe_next,
    describe_problem,
    describe_refusal,
)
from nbkp.mountengine.attached import AttachedDisk
from nbkp.mountengine.engines import DriveEngineName

type Filesystem = Literal["btrfs", "ext4", "xfs", "exfat"]
"""What a new drive can be formatted with."""

_ADDED_TO = f"{FRAGMENT_DIRS[DISKS_FILE]}/"


def add_cmd(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="What to call the volume")],
    disk: Annotated[
        str,
        typer.Option("--disk", help="The disk, by a name that `disks status` shows"),
    ],
    host: Annotated[
        str | None,
        typer.Option(
            "--host",
            help=(
                "SSH endpoint of the host, or localhost. Needed when there are several,"
                " this machine included"
            ),
            autocompletion=complete_hosts,
        ),
    ] = None,
    *,
    config: CONFIG_OPTION = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
    new: Annotated[
        bool,
        typer.Option(
            "--new",
            help=(
                "Describe the drive that `disks create-script` is to make of the disk,"
                " and not what the disk holds. A blank one is always new"
            ),
        ),
    ] = False,
    filesystem: Annotated[
        Filesystem,
        typer.Option(
            "--filesystem",
            # Typer would show the name of the alias.
            metavar=f"<{'|'.join(get_args(Filesystem.__value__))}>",
            help="For a new drive of a Linux host. A Mac makes it APFS",
        ),
    ] = "btrfs",
    encryption: Annotated[
        bool,
        typer.Option(
            "--encryption/--no-encryption",
            help="Whether a new drive is encrypted: with LUKS, or by APFS on a Mac",
        ),
    ] = True,
    write: Annotated[
        bool,
        typer.Option(
            "--write",
            help=f"Add the volume to the config, in a new file of {_ADDED_TO}",
        ),
    ] = False,
) -> None:
    """
    Describe a disk that is plugged in as a volume of the config.

    It reads what the disk holds: its UUID, its labels and its filesystem. For a new
    drive, it chooses them. It prints the volume for you to check, never changes a disk,
    and adds the volume to the config only with --write.

    Exits with code 1 when the disk cannot be described.
    """
    runtime = runtime_of(ctx)
    loaded = load_config_files_or_exit(
        runtime,
        config,
        output,
        syncs=SyncsFile.IGNORED,
    )
    cfg = loaded.config
    slug = _parse_free_name(name, loaded.volume_paths)
    chosen = choose_hosts(
        cfg,
        [host] if host is not None else None,
        output,
        platform=runtime.platform,
    )
    if len(chosen) != 1:
        message = f"choose one of {', '.join(chosen) or 'no host'} with --host"
        raise typer.BadParameter(message)
    [(host_name, engine)] = chosen.items()
    addition = describe_disk(
        slug,
        disk,
        _read_disks_or_exit(runtime, cfg, chosen, output),
        cfg,
        engine=engine,
        new=NewDrive(filesystem, encrypted=encryption),
        erase=new,
        new_uuid=lambda: str(uuid4()),
    )
    entry = (
        volume_entry(host_name, addition.mount) if addition.mount is not None else None
    )
    path = volume_path(runtime.find_config_dir(config), slug)
    written = write and entry is not None
    if write and entry is not None:
        _write_or_exit(path, slug, entry, output)
    match output:
        case OutputFormat.JSON:
            echo_json(addition_json(slug, addition, entry, path, written=written))
        case OutputFormat.HUMAN if entry is not None:
            typer.echo(yaml.safe_dump({slug: entry}, sort_keys=False, width=1000))
            for line in describe_next(slug, addition, path, written=written):
                typer.echo(line)
        case OutputFormat.HUMAN:
            typer.echo(f"Error: {disk}: {describe_refusal(addition)}.", err=True)
    if entry is None:
        raise typer.Exit(1)


def _read_disks_or_exit(
    runtime: Runtime,
    cfg: Config,
    host: Mapping[SshEndpointSlug, DriveEngineName],
    output: OutputFormat,
) -> tuple[AttachedDisk, ...]:
    """Return the disks of the only *host*."""
    hosts = with_hosts_as_volumes(cfg, host)
    resolved = resolve_endpoints(
        hosts,
        None,
        None,
        None,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    [found] = attached_disks(hosts, host, resolved, run=runtime.run)
    if found.problem is not None:
        _fail("not-read", describe_problem(found.problem), output)
    return found.disks


def _parse_free_name(name: str, taken: Mapping[VolumeSlug, Path]) -> VolumeSlug:
    """Return *name* as the slug of a new volume, or refuse it."""
    try:
        slug = TypeAdapter[VolumeSlug](
            Annotated[VolumeSlug, SLUG_RULE],
        ).validate_python(name)
    except ValidationError as e:
        message = f"{name}: use lowercase letters, digits and hyphens, 50 at most"
        raise typer.BadParameter(message) from e
    if slug in taken:
        message = (
            f"{taken[slug]} has a volume {slug} already. `nbkp disks detect --write`"
            " adds what it leaves out of the drive"
        )
        raise typer.BadParameter(message)
    return slug


def _write_or_exit(
    path: Path,
    slug: VolumeSlug,
    entry: Mapping[str, object],
    output: OutputFormat,
) -> None:
    try:
        write_volume(path, slug, entry)
    except DisksFileError as e:
        _fail("write-failed", f"nothing was written. {e}", output)


def _fail(reason: str, message: str, output: OutputFormat) -> NoReturn:
    match output:
        case OutputFormat.JSON:
            echo_json({"error": {"reason": reason, "message": message}})
        case OutputFormat.HUMAN:
            typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(1)
