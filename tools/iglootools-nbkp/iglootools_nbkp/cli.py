"""The `iglootools-nbkp` command."""

import os
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from iglootools.api import (
    Mark,
    format_size,
    load_settings,
    marked,
    regenerate_sections,
    say,
    warn,
    worktrees,
)

from iglootools_nbkp import configdocs, testmatrix
from iglootools_nbkp.clean import output
from iglootools_nbkp.clean.everything import (
    Computer,
    Deletion,
    delete_all,
    take_inventory,
)
from iglootools_nbkp.clean.found import Inventory
from iglootools_nbkp.clean.machines import resolve_machine_dirs
from tests._runtimes import machine

app = typer.Typer(
    help="Development commands specific to nbkp.",
    no_args_is_help=True,
)
docs_app = typer.Typer(help="Generate documentation.", no_args_is_help=True)
runtime_app = typer.Typer(help="Manage the test runtimes.", no_args_is_help=True)
app.add_typer(docs_app, name="docs")
app.add_typer(runtime_app, name="test-runtime")

_ROOT = Path(__file__).resolve().parents[3]


@docs_app.command("config-reference")
def generate_config_reference(
    *,
    check: Annotated[
        bool,
        typer.Option("--check", help="Fail if the document is out of date."),
    ] = False,
) -> None:
    """Regenerate the tables and notes of docs/config-reference.md."""
    regenerate_sections(
        _ROOT / "docs/config-reference.md",
        configdocs.render_sections(),
        name="config reference",
        task="configdocs",
        check=check,
    )


@docs_app.command("test-matrix")
def generate_test_matrix(
    *,
    check: Annotated[
        bool,
        typer.Option("--check", help="Fail if the document is out of date."),
    ] = False,
) -> None:
    """Regenerate the matrix of tests and test runtimes in docs/test-runtimes.md."""
    try:
        matrix = testmatrix.format_matrix(
            testmatrix.collect_tests(_ROOT),
            load_settings(_ROOT).suites or (),
        )
    except testmatrix.CollectionError as error:
        warn(f"Could not collect the tests: {error}")
        raise typer.Exit(1) from None
    regenerate_sections(
        _ROOT / "docs/test-runtimes.md",
        {"TEST MATRIX": matrix},
        name="test matrix",
        task="testmatrix",
        check=check,
    )


@runtime_app.callback()
def _test_runtime() -> None:
    """Keep `start` a subcommand, while it is the only one."""


@runtime_app.command("start")
def start(
    vms: Annotated[
        int | None,
        typer.Argument(
            min=1,
            help="How many VMs: the tests run a worker on each. By default, as many as"
            " this computer's cores and memory allow.",
        ),
    ] = None,
) -> None:
    """
    Start and provision the machines of the `machine` test runtime.

    They are VMs, which Lima runs: `mise run start-test-machines` fetches it. On a
    GitHub Actions runner, the runner itself takes their place.
    """
    try:
        machine.start_machines(vms)
    except subprocess.CalledProcessError as error:
        warn(f"Failed: {error}")
        raise typer.Exit(1) from None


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
    runs is left alone, as every checkout shares it. `mise run clean --computer` runs
    this after cleaning the checkouts.
    """
    inventory = take_inventory(
        Computer(
            checkouts=tuple(worktrees(_ROOT)),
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
