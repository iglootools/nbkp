"""The `iglootools-nbkp test-runtime` commands."""

import subprocess
from typing import Annotated

import typer
from iglootools.api import warn

from tests._runtimes import machine

app = typer.Typer(help="Manage the test runtimes.", no_args_is_help=True)


@app.callback()
def _test_runtime() -> None:
    """Keep `start` a subcommand, while it is the only one."""


@app.command("start")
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

    They are VMs, which Lima runs. mise installs it on a Mac. On a GitHub Actions
    runner, the runner itself takes their place.
    """
    try:
        machine.start_machines(vms)
    except subprocess.CalledProcessError as error:
        warn(f"Failed: {error}")
        raise typer.Exit(1) from None
