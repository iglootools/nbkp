"""The ``nbkp chaos verify`` command."""

import typer
from rich.console import Console

from nbkp.chaos.cli.session import errors_reported, folder_of, load_lab
from nbkp.chaos.output import format_verdict
from nbkp.cliwiring.runtime import runtime_of
lazy from nbkp.chaos.setup import Setup


def verify_cmd(ctx: typer.Context) -> None:
    """
    Run a backup, and check that nbkp takes what is broken as it should.

    When nothing is broken, the backup should succeed. Exits with code 1 when nbkp did
    something else than it should.
    """
    runtime = runtime_of(ctx)
    with errors_reported():
        setup = Setup.load(folder_of(runtime))
        verdict = setup.verify(load_lab(runtime))
        Console().print(format_verdict(setup.fault or "nothing is broken", verdict))
        if not verdict.passed:
            raise typer.Exit(1)
