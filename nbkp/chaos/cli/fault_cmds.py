"""The ``nbkp chaos`` commands that each break the drive in one way."""

import typer
from rich.console import Console

from nbkp.chaos.cli.session import errors_reported, folder_of, load_lab
from nbkp.chaos.output import format_caused
from nbkp.cliwiring.runtime import runtime_of
lazy from nbkp.chaos.faults import FAULTS
lazy from nbkp.chaos.lab import config_dir
lazy from nbkp.chaos.setup import Setup


def unplug_cmd(ctx: typer.Context) -> None:
    """Unplug the throwaway drive, before a backup starts."""
    _cause(ctx, "unplug")


def pull_out_cmd(ctx: typer.Context) -> None:
    """Have the throwaway drive pulled out during the next backup, after the files."""
    _cause(ctx, "pull-out")


def fill_cmd(ctx: typer.Context) -> None:
    """Fill the throwaway drive, so that a backup finds no space left."""
    _cause(ctx, "fill")


def relabel_cmd(ctx: typer.Context) -> None:
    """Give the throwaway drive another label, as another drive would have."""
    _cause(ctx, "relabel")


def clone_cmd(ctx: typer.Context) -> None:
    """Plug in a copy of the throwaway drive too, with the same UUIDs."""
    _cause(ctx, "clone")


def change_passphrase_cmd(ctx: typer.Context) -> None:
    """Give nbkp a passphrase that is not the throwaway drive's."""
    _cause(ctx, "change-passphrase")


def _cause(ctx: typer.Context, name: str) -> None:
    runtime = runtime_of(ctx)
    with errors_reported():
        folder = folder_of(runtime)
        Setup.load(folder).cause(name, load_lab(runtime))
        caused = format_caused(FAULTS[name], config_dir(folder))
        Console().print(caused, soft_wrap=True, highlight=False)
