"""The ``services`` command group: using a service by hand."""

import typer

from nbkp.services.cli.env_cmd import env_cmd
from nbkp.services.cli.exec_cmd import exec_cmd

app = typer.Typer(
    name="services",
    help="Use a service by hand, with the setup nbkp has for it",
    no_args_is_help=True,
)

app.command("env")(env_cmd)
app.command("exec")(exec_cmd)
