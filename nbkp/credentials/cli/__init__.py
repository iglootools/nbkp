"""The ``credentials`` command group: checks on the credential store."""

import typer

from nbkp.credentials.cli.get_cmd import get_cmd
from nbkp.credentials.cli.keyring_status_cmd import keyring_status_cmd

app = typer.Typer(
    name="credentials",
    help="Credential management commands",
    no_args_is_help=True,
)

app.command("get")(get_cmd)
app.command("keyring-status")(keyring_status_cmd)
