"""The ``services exec`` command."""

from typing import Annotated

import typer

from nbkp.cliwiring.config import load_config_or_exit
from nbkp.cliwiring.options import CONFIG_OPTION
from nbkp.cliwiring.runtime import runtime_of
from nbkp.config import SyncsFile
from nbkp.credentials import CredentialError
from nbkp.credentials.output import credential_error_message
from nbkp.services import build_variables, resolve_variables, without_previous
from nbkp.services.cli.common import (
    complete_services,
    fail,
    get_secret_command,
    service_or_exit,
)
from nbkp.services.output import format_not_started


def exec_cmd(
    ctx: typer.Context,
    service: Annotated[
        str,
        typer.Argument(
            help="Name of the service",
            autocompletion=complete_services,
        ),
    ],
    command: Annotated[
        list[str],
        typer.Argument(help="Command to run, after `--`"),
    ],
    config: CONFIG_OPTION = None,
) -> None:
    """
    Run one command on a service, with the setup nbkp has for it.

    It gets what `nbkp services env` sets, and the terminal keeps nothing of it:

        nbkp services exec my-cloud -- rclone lsf my-cloud:

    Exits with the code of the command, or 1 when it could not be started.
    """
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, syncs=SyncsFile.OPTIONAL)
    variables = build_variables(service_or_exit(cfg, service), runtime.home())
    environ = without_previous(runtime.environ)
    try:
        values = resolve_variables(
            variables,
            runtime.credential_fn(cfg, environ),
            get_secret_command(runtime, config),
        )
    except CredentialError as e:
        fail(credential_error_message(e))
    try:
        runtime.become(command, {**environ, **values})
    except OSError as e:
        fail(format_not_started(command[0], e))
