"""The `iglootools-nbkp computer` commands."""

import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from iglootools.api import Mark, format_size, marked, say, warn, worktrees

from iglootools_nbkp.computer import output
from iglootools_nbkp.computer.everything import (
    Computer,
    Deletion,
    delete_all,
    take_inventory,
)
from iglootools_nbkp.computer.found import Inventory
from iglootools_nbkp.computer.machines import resolve_machine_dirs
from iglootools_nbkp.paths import ROOT

app = typer.Typer(
    help="Manage what nbkp's development leaves on this computer.",
    no_args_is_help=True,
)


@app.callback()
def _computer() -> None:
    """Keep `clean` a subcommand, while it is the only one."""


@app.command("clean")
def clean_cmd(
    *,
    unlabeled: Annotated[
        bool,
        typer.Option(
            "--unlabeled",
            help="Also delete the untagged images and stopped build containers that"
            " lack nbkp's label. They may be other projects'.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", "-n", help="List what it would delete, and stop."),
    ] = False,
) -> None:
    """
    Delete what nbkp's development left on this computer.

    The virtual machines of the tests and of Colima, what the tests and the demo left
    in Docker, their temporary directories, and the downloads of the machines. What
    runs is left alone, as every checkout shares it.
    `iglootools repo project clean --computer` runs this after cleaning the checkouts.
    """
    inventory = take_inventory(
        Computer(
            checkouts=tuple(worktrees(ROOT)),
            machine_dirs=resolve_machine_dirs(os.environ, Path.home()),
            temp_dir=Path(tempfile.gettempdir()),
        ),
        datetime.now(UTC),
        unlabeled=unlabeled,
    )
    _print_inventory(inventory, dry_run=dry_run)
    if dry_run:
        return
    deletions = delete_all(inventory.to_delete, on_end=_print_deletion)
    if any(deletion.error is not None for deletion in deletions):
        raise typer.Exit(1)


def _print_inventory(inventory: Inventory, *, dry_run: bool) -> None:
    label = "[dry-run] " if dry_run else ""
    size = format_size(output.total_size(inventory.to_delete))
    say(
        # Docker counts what images share in the size of each.
        f"{label}To delete on this computer, up to {size}:"
        if inventory.to_delete
        else f"{label}Nothing to delete on this computer.",
    )
    for line in output.format_to_delete(inventory.to_delete):
        say(f"  {line}")
    for found in inventory.kept:
        say(marked(Mark.SKIPPED, output.format_kept(found)))
    for unchecked in inventory.unchecked:
        reason = output.format_error(unchecked.error)
        say(marked(Mark.SKIPPED, f"{unchecked.tool} was not checked: {reason}"))


def _print_deletion(deletion: Deletion) -> None:
    what = output.describe(deletion.found)
    if deletion.error is None:
        say(marked(Mark.OK, f"Deleted {what}"))
    else:
        reason = output.format_error(deletion.error)
        warn(marked(Mark.FAILED, f"Could not delete {what}: {reason}"))
