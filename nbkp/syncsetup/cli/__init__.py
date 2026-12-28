"""The ``nbkp syncs`` command group: preparing the volumes for their syncs."""

import typer

from nbkp.syncsetup.cli.init_cmd import init_cmd

app = typer.Typer(
    name="syncs",
    help="Prepare the volumes for the syncs, once the drives are ready",
    no_args_is_help=True,
)

app.command("init")(init_cmd)


@app.callback()
def _group() -> None:
    """Keep ``init`` a subcommand: Typer drops the name of an only one."""
