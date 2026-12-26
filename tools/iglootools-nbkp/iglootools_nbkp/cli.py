"""The `iglootools-nbkp` command."""

import subprocess
from pathlib import Path
from typing import Annotated

import typer
from iglootools.api import load_settings, regenerate_sections, warn

from iglootools_nbkp import testmatrix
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


@docs_app.callback()
def _docs() -> None:
    """Keep `test-matrix` a subcommand, while it is the only one."""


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
