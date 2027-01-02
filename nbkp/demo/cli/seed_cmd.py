"""The ``nbkp-demo seed`` command."""

import shlex
import sys
from collections.abc import Sequence
from pathlib import Path
from textwrap import dedent
from typing import Annotated

import typer
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt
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
    REMOTE_DRIVES_PATH,
    REMOTE_UNPLUGGED_PATH,
    STORAGE_CONTAINER_NAME,
)

_console = Console()
_err_console = Console(stderr=True)

_TWO_DEMOS = dedent("""\
    --no-privileged   Without special rights
      Ordinary containers, without access to the devices of your computer.
      Shows a server behind a bastion, rsync, git, Forgejo, S3, PostgreSQL, restic,
      Borg 2 and a command, hard-link snapshots, and a drive that is missing.
      Folders stand for the drives.

    --privileged      Everything
      One container gets --privileged, which makes it as powerful as root on the
      machine that runs Docker. Adds what has to be mounted: an encrypted (LUKS)
      volume and drives that nbkp unlocks and mounts, and btrfs and reflink
      snapshots.""")
"""What each demo shows, and what it asks for, for the user to pick one."""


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
    privileged: Annotated[
        bool | None,
        typer.Option(
            "--privileged/--no-privileged",
            help="Which demo: everything, with a container as powerful as root on the"
            " machine that runs Docker, or what containers without special rights can"
            " show. Explained and asked for when not given (requires --docker).",
            show_default=False,
        ),
    ] = None,
    luks: Annotated[
        bool,
        typer.Option(
            "--luks/--no-luks",
            help="Use LUKS-encrypted btrfs volume (requires --privileged"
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
            " one in the place of the third (requires --docker). Folders stand for"
            " them with --no-privileged.",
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
    borg: Annotated[
        bool,
        typer.Option(
            "--borg/--no-borg",
            help="Back up to an encrypted repository of Borg 2, a beta (requires"
            " --docker).",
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
            " restic and Borg repositories are retrieved at runtime. Only relevant with"
            " --luks, --database, --restic or --borg.",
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
    ssh_key: Annotated[
        Path | None,
        typer.Option(
            "--ssh-key",
            help="Use the containers 'bastion' and 'backup-server', which run already"
            " and accept this private key, rather than start some. For the"
            " containers of Docker Compose.",
            dir_okay=False,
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
    """
    Create a temp folder with config and test data.

    There are two demos: one in containers without special rights, and one with
    everything, which needs a privileged container.
    """
    full = docker and (
        privileged if privileged is not None else _ask_for_demo_or_exit()
    )
    chosen = {
        GraphPart.GIT: git,
        GraphPart.FORGE: forge,
        GraphPart.DRIVES: drives,
        GraphPart.S3: s3,
        GraphPart.DATABASE: database,
        GraphPart.RESTIC: restic,
        GraphPart.BORG: borg,
        GraphPart.COMMAND: command,
    }
    parts = frozenset(part for part, wanted in chosen.items() if wanted)
    if dry_run:
        _print_plan(
            seed_plan(
                base_dir,
                docker=docker,
                luks=luks,
                parts=parts,
                privileged=full,
                start_containers=ssh_key is None,
            ),
        )
        return
    steps = seed_steps(
        docker=docker,
        luks=luks,
        parts=parts,
        privileged=full,
        start_containers=ssh_key is None,
    )
    with StepProgressBar(len(steps)) as bar:
        try:
            result = seed_demo(
                base_dir,
                docker=docker,
                luks=luks,
                parts=parts,
                privileged=full,
                ssh_key=ssh_key,
                big_file_size=big_file_size,
                bandwidth_limit=bandwidth_limit,
                credential_provider=credential_provider,
                on_step_start=bar.on_start,
                on_step_end=bar.on_end,
            )
        except SeedError as e:
            _print_seed_error(e, docker=docker and ssh_key is None, privileged=full)
            raise typer.Exit(1) from e

    _print_summary(
        result,
        docker=docker,
        containers_ran=ssh_key is not None,
        credential_provider=credential_provider,
    )


def _ask_for_demo_or_exit() -> bool:
    """
    Explain the two demos, and return whether the user picks the privileged one.

    Exits with a usage error when there is nobody to ask.
    """
    if not (sys.stdin.isatty() and _err_console.is_terminal):
        _err_console.print(
            Text("Pick a demo with --privileged or --no-privileged:\n"),
        )
        _err_console.print(Text(_TWO_DEMOS), highlight=False)
        raise typer.Exit(2)
    _err_console.print(
        Panel(Text(_TWO_DEMOS), title="Two demos", border_style="blue", padding=(0, 1)),
    )
    answer = Prompt.ask(
        "Which one?",
        choices=["no-privileged", "privileged"],
        default="no-privileged",
        console=_err_console,
    )
    return answer == "privileged"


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
                " volume out. --no-privileged mounts nothing at all."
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


def _print_seed_error(e: SeedError, *, docker: bool, privileged: bool) -> None:
    _err_console.print(Text(format_seed_error(e), style="red"), highlight=False)
    if docker and e.may_leave_containers:
        _err_console.print(
            Text("The demo containers may still be running. To remove them:"),
        )
        _err_console.print(
            Text(_docker_teardown(privileged=privileged)),
            highlight=False,
        )


def _print_plan(steps: list[str]) -> None:
    for step in steps:
        _console.print(dry_run_labeled(f"Would {step}"), highlight=False)


def _print_summary(
    result: SeedResult,
    *,
    docker: bool,
    containers_ran: bool,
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

    _print_commands(
        result,
        docker=docker,
        containers_ran=containers_ran,
        credential_provider=credential_provider,
    )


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

    # Prune old snapshots
    nbkp snapshots prune --config "$CFG"

    # Generate standalone bash script to stdout (it only runs rsync syncs)
    nbkp sh --config "$SH_CFG\"""")

_MOUNT_COMMANDS = dedent("""\
    # Mount the disks (the standalone bash script does not handle disk management)
    nbkp disks mount --config "$CFG"

    # Show the status of the disks
    nbkp disks status --config "$CFG\"""")

_SCRIPT_COMMANDS = dedent("""\
    # Write script to file, validate, and run
    nbkp sh --config "$SH_CFG" -o "$SH" \\
      && bash -n "$SH" \\
      && "$SH" --dry-run \\
      && "$SH"

    # With relative paths (src and dst)
    nbkp sh --config "$SH_CFG" -o "$SH" --relative-src --relative-dst \\
      && bash -n "$SH" \\
      && "$SH" --dry-run \\
      && "$SH\"""")

_UMOUNT_COMMANDS = dedent("""\
    # Unmount the disks
    nbkp disks umount --config "$CFG\"""")


def _plug_in_commands(*, mounted: bool, containers_ran: bool) -> str:
    plug_in = (
        [*(["sudo"] if containers_ran else []), *PLUG_IN_DRIVE, DRIVE_MISSING]
        if mounted
        else [
            "mv",
            f"{REMOTE_UNPLUGGED_PATH}/{DRIVE_MISSING}",
            f"{REMOTE_DRIVES_PATH}/",
        ]
    )
    return dedent(f"""\
        # Plug the missing drive in, and back up to it
        {_on_storage_host(plug_in, containers_ran=containers_ran)}
        nbkp run --config "$CFG" --sync copy-to-{DRIVE_MISSING}""")


def _on_storage_host(command: Sequence[str], *, containers_ran: bool) -> str:
    """Return how to run *command* there: Compose's laptop has SSH, but no Docker."""
    return shlex.join(
        [
            *(
                ["ssh", "backup-server"]
                if containers_ran
                else ["docker", "exec", STORAGE_CONTAINER_NAME]
            ),
            *command,
        ],
    )


def _docker_teardown(*, privileged: bool) -> str:
    detach = f"docker exec {STORAGE_CONTAINER_NAME} {shlex.join(DETACH_DRIVES)}"
    return "\n".join(
        [
            "# Teardown containers and network",
            *([detach] if privileged else []),
            f"docker rm -f {STORAGE_CONTAINER_NAME} {BASTION_CONTAINER_NAME}",
            f"docker network rm {NETWORK_NAME}",
        ],
    )


def commands_script(
    result: SeedResult,
    *,
    docker: bool,
    containers_ran: bool = False,
    credential_provider: CredentialProvider,
) -> str:
    """
    Build the suggested shell session from dedented blocks.

    Blocks are joined *after* dedenting — splicing multi-line text into a
    dedent template would need the template's indent hardcoded — and the
    paths are shell-quoted, with every use of ``$CFG`` / ``$SH`` in quotes.

    *containers_ran* says that the seed did not start the containers, so that there is
    no teardown for them.
    """
    volumes = result.config.volumes
    missing = volumes.get(DRIVE_MISSING)
    mounts = any(volume.mount is not None for volume in volumes.values())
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
            *(
                [
                    _plug_in_commands(
                        mounted=missing.mount is not None,
                        containers_ran=containers_ran,
                    ),
                ]
                if missing is not None
                else []
            ),
            _OTHER_COMMANDS,
            *([_MOUNT_COMMANDS] if mounts else []),
            _SCRIPT_COMMANDS,
            *([_UMOUNT_COMMANDS] if mounts else []),
            *(
                [_docker_teardown(privileged=mounts)]
                if docker and not containers_ran
                else []
            ),
        ],
    )


def _print_commands(
    result: SeedResult,
    *,
    docker: bool,
    containers_ran: bool,
    credential_provider: CredentialProvider,
) -> None:
    _console.print(
        Panel(
            Syntax(
                commands_script(
                    result,
                    docker=docker,
                    containers_ran=containers_ran,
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
