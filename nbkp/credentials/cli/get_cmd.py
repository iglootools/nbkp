"""The ``credentials get`` command."""

from typing import Annotated

import typer

from nbkp.cliwiring.completion import complete_names
from nbkp.cliwiring.config import load_config_or_exit, require_known
from nbkp.cliwiring.options import CONFIG_OPTION
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.runtime import runtime_of
from nbkp.config import CredentialId, SyncsFile
from nbkp.credentials import CredentialError
from nbkp.credentials.output import TERMINAL_REFUSED, credential_error_message


def get_cmd(
    ctx: typer.Context,
    credential_id: Annotated[
        str,
        typer.Argument(
            help="Id of the secret: a `credential-id` or `passphrase-id` of the config",
            autocompletion=complete_names(
                lambda config, _: config.known_credential_ids(),
                syncs=SyncsFile.OPTIONAL,
            ),
        ),
    ],
    config: CONFIG_OPTION = None,
) -> None:
    """
    Print one secret of the config, for a program to read.

    It is what `nbkp services env` has a tool run, such as rclone in
    RCLONE_PASSWORD_COMMAND. Refuses to print to a terminal, where the secret would stay
    on the screen. Exits 1 when the secret cannot be retrieved.
    """
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, syncs=SyncsFile.OPTIONAL)
    known = cfg.known_credential_ids()
    require_known(
        "credential",
        [] if credential_id in known else [credential_id],
        known,
        OutputFormat.HUMAN,
    )
    if runtime.is_terminal():
        typer.echo(f"Error: {TERMINAL_REFUSED}", err=True)
        raise typer.Exit(1)
    try:
        secret = runtime.credential_fn(cfg)(CredentialId(credential_id))
    except CredentialError as e:
        typer.echo(f"Error: {credential_error_message(e)}", err=True)
        raise typer.Exit(1) from e
    typer.echo(secret.get_secret_value())
