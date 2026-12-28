"""The ``nbkp chaos repair`` command."""

import typer

from nbkp.chaos.cli.session import errors_reported, folder_of, load_lab
from nbkp.cliwiring.runtime import runtime_of
lazy from nbkp.chaos.setup import Setup


def repair_cmd(ctx: typer.Context) -> None:
    """Undo what is broken. `nbkp chaos verify` then checks that nbkp works again."""
    runtime = runtime_of(ctx)
    with errors_reported():
        Setup.load(folder_of(runtime)).repair(load_lab(runtime))
        typer.echo("Repaired. The next backup should succeed: nbkp chaos verify")
