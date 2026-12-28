"""The ``nbkp chaos stop`` command."""

import typer

from nbkp.chaos.cli.session import errors_reported, folder_of
from nbkp.cliwiring.runtime import runtime_of
lazy from nbkp.chaos.setup import Setup


def stop_cmd(ctx: typer.Context) -> None:
    """Remove the host, its drive and the config that `nbkp chaos start` made."""
    with errors_reported():
        Setup.load(folder_of(runtime_of(ctx))).stop()
        typer.echo("Removed.")
