"""The ``nbkp-demo seed`` command."""

import shlex
from pathlib import Path
from textwrap import dedent
from typing import Annotated

import typer
from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.text import Text

from nbkp.cliwiring.options import expand_user_path
from nbkp.cliwiring.progress import StepProgressBar
from nbkp.config import CredentialId, CredentialProvider, passphrase_env_var
from nbkp.credentials import collect_credential_uses
from nbkp.disks import MountResult, UmountResult
from nbkp.disks.output import mount_failure_detail, umount_failure_detail
from nbkp.theme import dry_run_labeled
lazy from nbkp.demo.graph import DRIVE_MISSING, GraphPart
lazy from nbkp.demo.seed import (
    SeedError,
    SeedErrorKind,
    SeedResult,
    seed_demo,
    seed_plan,
    seed_steps,
)
lazy from nbkp.remote.testkit.constants import (
    BASTION_CONTAINER_NAME,
    DETACH_DRIVES,
    LUKS_PASSPHRASE,
    NETWORK_NAME,
    PLUG_IN_DRIVE,
    STORAGE_CONTAINER_NAME,
)

_console = Console()
_err_console = Console(stderr=True)


def _credential_instructions(
    provider: CredentialProvider,
    credential_ids: list[CredentialId],
) -> list[str]:
    """Return what to run first, for nbkp to get the secret that the demo uses."""
    if not credential_ids:
        return ["# No passphrase or password needed for this config"]
    match provider:
        case CredentialProvider.ENV:
            return [
                f'export {passphrase_env_var(credential_id)}="{LUKS_PASSPHRASE}"'
                for credential_id in credential_ids
            ]
        case CredentialProvider.KEYRING:
            return [
                "# Store the demo's passphrase in the keyring (one-time):",
                *(f"keyring set nbkp {id_}" for id_ in credential_ids),
                f"#   (enter each time: {LUKS_PASSPHRASE})",
            ]
        case CredentialProvider.PROMPT:
            return [
                f"# You will be prompted at runtime for: {', '.join(credential_ids)}",
                f"# Passphrase: {LUKS_PASSPHRASE}",
            ]
        case CredentialProvider.COMMAND:
            return [
                "# The config's credential-command prints the passphrase.",
                f"# Passphrase: {LUKS_PASSPHRASE}",
            ]


def seed_cmd(
    big_file_size: Annotated[
        int,
        typer.Option(
            "--big-file-size",
            help="Size in MB for large files (e.g. 100, 1024)."
            " When set, large files are written at this size"
            " to slow down syncs."
            " Set to 0 to disable.",
        ),
    ] = 1,
    *,
    docker: Annotated[
        bool,
        typer.Option(
            "--docker/--no-docker",
            help="Start a Docker container for remote syncs.",
        ),
    ] = True,
    luks: Annotated[
        bool,
        typer.Option(
            "--luks/--no-luks",
            help="Use LUKS-encrypted btrfs volume (requires --docker"
            " and dm-crypt kernel module).",
        ),
    ] = True,
    git: Annotated[
        bool,
        typer.Option(
            "--git/--no-git",
            help="Mirror git repositories of a local server (requires --docker).",
        ),
    ] = True,
    forge: Annotated[
        bool,
        typer.Option(
            "--forge/--no-forge",
            help="Mirror every repository of a user of a local Forgejo server (requires"
            " --docker, and the 'forge' extra when nbkp runs).",
        ),
    ] = True,
    drives: Annotated[
        bool,
        typer.Option(
            "--drives/--no-drives",
            help="Back up to three drives: one plugged in, one missing, and a wrong"
            " one in the place of the third (requires --docker).",
        ),
    ] = True,
    s3: Annotated[
        bool,
        typer.Option(
            "--s3/--no-s3",
            help="Upload to a local S3 server with rclone (requires --docker).",
        ),
    ] = True,
    database: Annotated[
        bool,
        typer.Option(
            "--database/--no-database",
            help="Dump a PostgreSQL database (requires --docker).",
        ),
    ] = True,
    restic: Annotated[
        bool,
        typer.Option(
            "--restic/--no-restic",
            help="Back up to an encrypted restic repository (requires --docker).",
        ),
    ] = True,
    command: Annotated[
        bool,
        typer.Option(
            "--command/--no-command",
            help="Run a command of your own as a sync: one that lists the packages of"
            " the server (requires --docker).",
        ),
    ] = True,
    bandwidth_limit: Annotated[
        int,
        typer.Option(
            "--bandwidth-limit",
            help="Rsync bandwidth limit in KiB/s"
            " (e.g. 100 for ~100 KiB/s)."
            " Set to 0 to disable.",
        ),
    ] = 250,
    credential_provider: Annotated[
        CredentialProvider,
        typer.Option(
            "--credential-provider",
            help="How the LUKS passphrase and the passwords of the database and of the"
            " restic repository are retrieved at runtime. Only relevant with --luks,"
            " --database or --restic.",
        ),
    ] = CredentialProvider.KEYRING,
    base_dir: Annotated[
        Path | None,
        typer.Option(
            "--base-dir",
            help="Use a fixed directory instead of a random"
            " temp folder. Created if it does not exist.",
            file_okay=False,
            dir_okay=True,
            callback=expand_user_path,
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            "-n",
            help="List the steps without creating directories or containers.",
        ),
    ] = False,
) -> None:
    """Create a temp folder with config and test data."""
    chosen = {
        GraphPart.GIT: git,
        GraphPart.FORGE: forge,
        GraphPart.DRIVES: drives,
        GraphPart.S3: s3,
        GraphPart.DATABASE: database,
        GraphPart.RESTIC: restic,
        GraphPart.COMMAND: command,
    }
    parts = frozenset(part for part, wanted in chosen.items() if wanted)
    if dry_run:
        _print_plan(seed_plan(base_dir, docker=docker, luks=luks, parts=parts))
        return
    steps = seed_steps(docker=docker, luks=luks, parts=parts)
    with StepProgressBar(len(steps)) as bar:
        try:
            result = seed_demo(
                base_dir,
                docker=docker,
                luks=luks,
                parts=parts,
                big_file_size=big_file_size,
                bandwidth_limit=bandwidth_limit,
                credential_provider=credential_provider,
                on_step_start=bar.on_start,
                on_step_end=bar.on_end,
            )
        except SeedError as e:
            _print_seed_error(e, docker=docker)
            raise typer.Exit(1) from e

    _print_summary(result, docker=docker, credential_provider=credential_provider)


def format_seed_error(e: SeedError) -> str:
    """Return the message shown to the user for a seed failure, with what to do."""
    match e.kind:
        case SeedErrorKind.DOCKER_EXTRA_MISSING:
            return (
                "Docker support requires the 'docker' extra."
                " Install it with: uv tool install 'nbkp[docker]'"
                " (or use --no-docker)."
            )
        case SeedErrorKind.DOCKER_UNAVAILABLE:
            return f"Docker is not available: {e.detail}"
        case SeedErrorKind.DOCKER_DIR_MISSING:
            return f"Docker directory not found: {e.detail}"
        case SeedErrorKind.DOCKER_FAILED:
            return f"Docker failed: {e.detail}"
        case SeedErrorKind.SSH_NOT_READY:
            return f"A demo container did not start SSH: {e.detail}"
        case SeedErrorKind.REMOTE_COMMAND_FAILED:
            return f"A command in a demo container failed: {e.detail}"
        case SeedErrorKind.STORAGE_SETUP_FAILED:
            return (
                f"Setting up the storage container failed: {e.detail}\n"
                "If Docker's kernel has no dm-crypt, --no-luks leaves the encrypted"
                " volume out."
            )
        case SeedErrorKind.MOUNT_FAILED:
            return f"Mount failed: {_lifecycle_failure(e)}"
        case SeedErrorKind.UMOUNT_FAILED:
            return (
                f"Umount failed: {_lifecycle_failure(e)}. A volume"
                " may still be mounted; run nbkp disks umount on the seeded config."
            )
        case SeedErrorKind.FILE_OPERATION_FAILED:
            return f"Writing the demo files failed: {e.detail}"
        case SeedErrorKind.SSH_FAILED:
            return f"SSH to a demo container failed: {e.detail}"
        case SeedErrorKind.SSH_CONFIG_INVALID:
            return f"Your SSH config has a value nbkp cannot use: {e.detail}"
        case SeedErrorKind.SEED_DIR_REUSED:
            return (
                f"{e.detail} is left from an earlier seed. Tear that demo down,"
                " then seed into a new or empty --base-dir."
            )


def _lifecycle_failure(e: SeedError) -> str:
    """Render the failed mount or umount *e* carries, else its detail."""
    match e.result:
        case MountResult():
            detail = mount_failure_detail(e.result)
        case UmountResult():
            detail = umount_failure_detail(e.result)
        case None:
            detail = None
    return detail or e.detail or "unknown error"


def _print_seed_error(e: SeedError, *, docker: bool) -> None:
    _err_console.print(Text(format_seed_error(e), style="red"), highlight=False)
    if docker and e.may_leave_containers:
        _err_console.print(
            Text("The demo containers may still be running. To remove them:"),
        )
        _err_console.print(Text(_docker_teardown()), highlight=False)


def _print_plan(steps: list[str]) -> None:
    for step in steps:
        _console.print(dry_run_labeled(f"Would {step}"), highlight=False)


def _print_summary(
    result: SeedResult,
    *,
    docker: bool,
    credential_provider: CredentialProvider,
) -> None:
    rows = [
        ("Seed directory", str(result.base_dir)),
        ("Config directory", str(result.config_dir)),
        *(
            [
                ("Bastion", f"{BASTION_CONTAINER_NAME} (port {result.bastion_port})"),
                ("Storage", f"{STORAGE_CONTAINER_NAME} (port {result.storage_port})"),
            ]
            if result.bastion_port is not None and result.storage_port is not None
            else []
        ),
    ]
    label_w = max(len(r[0]) for r in rows)
    summary = Text("\n").join(
        Text.assemble((f"{label:<{label_w}}  ", "bold"), value) for label, value in rows
    )
    _console.print(Panel(summary, border_style="blue", padding=(0, 1)))

    _print_commands(result, docker=docker, credential_provider=credential_provider)


_BACKUP_COMMANDS = dedent("""\
    # Show parsed configuration
    nbkp config show --config "$CFG"

    # Show configuration as JSON
    nbkp config show --config "$CFG" --output json

    # Disk and sync health checks
    nbkp preflight check --config "$CFG"

    # Preview what rsync would do without changes
    nbkp run --config "$CFG" --dry-run

    # Execute backup syncs
    nbkp run --config "$CFG\"""")

_OTHER_COMMANDS = dedent("""\
    # Show snapshot details
    nbkp snapshots show --config "$CFG"

    # Prune old btrfs snapshots
    nbkp snapshots prune --config "$CFG"

    # Mount the disks (the standalone bash script does not handle disk management)
    nbkp disks mount --config "$CFG"

    # Show the status of the disks
    nbkp disks status --config "$CFG"

    # Generate standalone bash script to stdout (it only runs rsync syncs)
    nbkp sh --config "$SH_CFG"

    # Write script to file, validate, and run
    nbkp sh --config "$SH_CFG" -o "$SH" \\
      && bash -n "$SH" \\
      && "$SH" --dry-run \\
      && "$SH"

    # With relative paths (src and dst)
    nbkp sh --config "$SH_CFG" -o "$SH" --relative-src --relative-dst \\
      && bash -n "$SH" \\
      && "$SH" --dry-run \\
      && "$SH"

    # Unmount the disks
    nbkp disks umount --config "$CFG\"""")


def _plug_in_commands() -> str:
    plug_in = shlex.join([*PLUG_IN_DRIVE, DRIVE_MISSING])
    return dedent(f"""\
        # Plug the missing drive in, and back up to it
        docker exec {STORAGE_CONTAINER_NAME} {plug_in}
        nbkp run --config "$CFG" --sync copy-to-{DRIVE_MISSING}""")


def _docker_teardown() -> str:
    return dedent(f"""\
        # Teardown containers and network
        docker exec {STORAGE_CONTAINER_NAME} {shlex.join(DETACH_DRIVES)}
        docker rm -f {STORAGE_CONTAINER_NAME} {BASTION_CONTAINER_NAME}
        docker network rm {NETWORK_NAME}""")


def commands_script(
    result: SeedResult,
    *,
    docker: bool,
    credential_provider: CredentialProvider,
) -> str:
    """
    Build the suggested shell session from dedented blocks.

    Blocks are joined *after* dedenting — splicing multi-line text into a
    dedent template would need the template's indent hardcoded — and the
    paths are shell-quoted, with every use of ``$CFG`` / ``$SH`` in quotes.
    """
    variables = "\n".join(
        [
            f"CFG={shlex.quote(str(result.config_dir))}",
            # The script that `nbkp sh` generates runs rsync syncs only.
            f"SH_CFG={shlex.quote(str(result.script_config_dir))}",
            f"SH={shlex.quote(str(result.base_dir / 'backup.sh'))}",
        ],
    )
    credential_ids = [*collect_credential_uses(result.config)]
    return "\n\n".join(
        [
            variables,
            "\n".join(_credential_instructions(credential_provider, credential_ids)),
            _BACKUP_COMMANDS,
            # Before the disks are mounted, which fails for one that is missing.
            *([_plug_in_commands()] if DRIVE_MISSING in result.config.volumes else []),
            _OTHER_COMMANDS,
            *([_docker_teardown()] if docker else []),
        ],
    )


def _print_commands(
    result: SeedResult,
    *,
    docker: bool,
    credential_provider: CredentialProvider,
) -> None:
    _console.print(
        Panel(
            Syntax(
                commands_script(
                    result,
                    docker=docker,
                    credential_provider=credential_provider,
                ),
                "bash",
                theme="monokai",
                background_color="default",
                word_wrap=True,
            ),
            title="[bold]Try[/bold]",
            border_style="green",
            padding=(0, 1),
        ),
    )
