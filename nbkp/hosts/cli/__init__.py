"""The ``nbkp hosts`` command group: setting up the hosts nbkp backs up to."""

import typer

from nbkp.hosts.cli.setup_cmd import setup_cmd
from nbkp.hosts.cli.setup_script_cmd import setup_script_cmd

app = typer.Typer(
    name="hosts",
    help="Set up the machines, before their drives and syncs",
    no_args_is_help=True,
)

app.command("setup")(setup_cmd)
app.command("setup-script")(setup_script_cmd)
