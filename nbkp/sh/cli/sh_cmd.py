"""The ``nbkp sh`` command: write the config out as a standalone bash script."""

import os
import stat
import sys
from pathlib import Path
from typing import Annotated

import typer

from nbkp.cliwiring.config import load_config_files_or_exit, resolve_endpoints
from nbkp.cliwiring.identity import exit_on_leftovers
from nbkp.cliwiring.invocation import relative_path
from nbkp.cliwiring.options import (
    CONFIG_OPTION,
    EXCLUDE_LOCATION_OPTION,
    LOCATION_OPTION,
    NETWORK_OPTION,
    expand_user_path,
)
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.runtime import Runtime, runtime_of
from nbkp.config import Config
from nbkp.lockfile import LOCK_FILE, Lock, read_lock_file
from nbkp.sh import (
    ScriptOptions,
    UnsupportedEngineError,
    VolumeWithoutPathError,
    discover_mountpoints,
    generate_script,
    syncs_left_out,
)
from nbkp.sh.output import (
    format_discovered_mountpoint,
    format_relative_needs_output_file,
    format_syncs_left_out,
    format_unsupported_engine,
    format_volume_without_path,
    format_write_failed,
    format_written,
)


def sh_cmd(
    ctx: typer.Context,
    config: CONFIG_OPTION = None,
    output_file: Annotated[
        Path | None,
        typer.Option(
            "--output-file",
            "-o",
            help="Write script to file (made executable)",
            file_okay=True,
            dir_okay=False,
            callback=expand_user_path,
        ),
    ] = None,
    *,
    relative_src: Annotated[
        bool,
        typer.Option(
            "--relative-src",
            help=(
                "Make source paths relative to script location (requires --output-file)"
            ),
        ),
    ] = False,
    relative_dst: Annotated[
        bool,
        typer.Option(
            "--relative-dst",
            help=(
                "Make destination paths relative to"
                " script location"
                " (requires --output-file)"
            ),
        ),
    ] = False,
    location: LOCATION_OPTION = None,
    exclude_location: EXCLUDE_LOCATION_OPTION = None,
    network: NETWORK_OPTION = None,
    portable: Annotated[
        bool,
        typer.Option(
            "--portable/--no-portable",
            help="Generate bash 3.2-compatible script",
        ),
    ] = True,
    platform: Annotated[
        str,
        typer.Option(
            "--platform",
            help=(
                "Target platform for snapshot timestamp format and for how a"
                " local volume's filesystem type is read (e.g. 'darwin',"
                " 'linux'). Defaults to the current OS."
            ),
            # sys.platform varies by OS, so the generated CLI docs would differ
            # between macOS and Linux, breaking CI's lint-clidocs.
            show_default=False,
        ),
    ] = sys.platform,
) -> None:
    """
    Compile the config into a self-contained bash script.

    The generated script backs up as `run` does, without requiring Python or the
    config file at runtime.

    It only uses the drives and folders that nbkp.lock, beside the config, has now.
    Generate it again when they change.

    Only rsync syncs are supported yet, with all their snapshots: a config with an
    enabled sync of another type is refused.

    This is useful for deploying to systems without Python, or eyeballing the
    actual commands before letting anything touch your data.
    """
    if (relative_src or relative_dst) and output_file is None:
        typer.echo(format_relative_needs_output_file(), err=True)
        raise typer.Exit(2)

    runtime = runtime_of(ctx)
    cfg, lock = _load_or_exit(runtime, config)
    resolved = resolve_endpoints(
        cfg,
        location,
        exclude_location,
        network,
        ssh_config_path=runtime.ssh_config_path(),
    )
    mountpoints = discover_mountpoints(cfg, resolved, run=runtime.run)
    try:
        script = generate_script(
            mountpoints.config,
            ScriptOptions(
                config_path=config,
                output_file=output_file,
                relative_src=relative_src,
                relative_dst=relative_dst,
                portable=portable,
                platform=platform,
            ),
            now=runtime.clock(),
            resolved_endpoints=resolved,
            lock=lock,
        )
    except UnsupportedEngineError as e:
        typer.echo(format_unsupported_engine(e), err=True)
        raise typer.Exit(2) from e
    except VolumeWithoutPathError as e:
        # A configuration error, as far as sh can tell: the volume has no
        # path, and no mountpoint was found to stand in for it.
        typer.echo(format_volume_without_path(e, mountpoints), err=True)
        raise typer.Exit(2) from e
    for slug, path in mountpoints.discovered.items():
        typer.echo(format_discovered_mountpoint(slug, path), err=True)
    if left_out := syncs_left_out(cfg, lock):
        typer.echo(format_syncs_left_out(left_out), err=True)
    if output_file is not None:
        try:
            write_script_file(output_file, script)
        except OSError as e:
            typer.echo(format_write_failed(relative_path(output_file), e), err=True)
            raise typer.Exit(1) from e
        typer.echo(format_written(relative_path(output_file)), err=True)
    else:
        typer.echo(script)


def _load_or_exit(runtime: Runtime, config: Path | None) -> tuple[Config, Lock]:
    """Return the config and its lock, with a warning when they do not agree."""
    loaded = load_config_files_or_exit(runtime, config)
    lock_file = loaded.directory / LOCK_FILE
    exit_on_leftovers(lock_file, loaded.config, OutputFormat.HUMAN, only_warn=True)
    return loaded.config, read_lock_file(lock_file)


def write_script_file(path: Path, script: str) -> None:
    """
    Write *script* to *path*, executable, in one atomic step.

    Written under a temporary name and renamed over *path*: bash reads a
    script as it runs, so rewriting it in place while a copy runs (from
    cron) would have that copy execute a mix of the old and new versions.
    The rename leaves it reading the old file to the end.
    """
    tmp = path.with_name(f".{path.name}.nbkp-tmp-{os.getpid()}")
    try:
        tmp.write_text(script, encoding="utf-8")
        mode = (path if path.exists() else tmp).stat().st_mode
        tmp.chmod(stat.S_IMODE(mode) | stat.S_IXUSR | stat.S_IXGRP)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
