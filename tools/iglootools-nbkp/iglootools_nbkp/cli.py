"""The `iglootools-nbkp` command."""

import subprocess
from typing import Annotated

import typer
from rich.console import Console

from tests._runtimes import machine

app = typer.Typer(
    help="Development commands specific to nbkp.",
    no_args_is_help=True,
)
runtime_app = typer.Typer(help="Manage the test runtimes.", no_args_is_help=True)
app.add_typer(runtime_app, name="test-runtime")

_stderr = Console(stderr=True, soft_wrap=True, highlight=False, markup=False)


@runtime_app.callback()
def _test_runtime() -> None:
    """Keep `start` a subcommand, while it is the only one."""


@runtime_app.command("start")
def start(
    vms: Annotated[
        int,
        typer.Argument(min=1, help="How many VMs: the tests run a worker on each."),
    ] = 1,
) -> None:
    """
    Start and provision the machines of the `machine` test runtime.

    They are VMs, which Lima runs: `mise run start-test-machines` fetches it. On a
    GitHub Actions runner, the runner itself takes their place.
    """
    try:
        machine.start_machines(vms)
    except subprocess.CalledProcessError as error:
        _stderr.print(f"Failed: {error}")
        raise typer.Exit(1) from None
