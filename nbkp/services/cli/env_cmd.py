"""The ``services env`` command."""

from pathlib import Path
from typing import Annotated

import typer

from nbkp.cliwiring.config import load_config_or_exit
from nbkp.cliwiring.invocation import Invocation
from nbkp.cliwiring.options import CONFIG_OPTION
from nbkp.cliwiring.runtime import Runtime, runtime_of
from nbkp.config import SyncsFile
from nbkp.credentials import CredentialError, is_prefetchable
from nbkp.credentials.output import credential_error_message
from nbkp.services import (
    Shell,
    build_variables,
    credential_ids_in,
    find_shell,
    previous_variables,
    render_setup,
    render_undo,
    without_previous,
)
from nbkp.services.cli.common import (
    complete_services,
    fail,
    get_secret_command,
    service_or_exit,
)
from nbkp.services.output import (
    NO_SERVICE,
    NOTHING_TO_UNDO,
    UNKNOWN_SHELL,
    format_eval_hint,
)


def env_cmd(
    ctx: typer.Context,
    service: Annotated[
        str | None,
        typer.Argument(
            help="Name of the service. Not needed with --unset",
            autocompletion=complete_services,
        ),
    ] = None,
    *,
    unset: Annotated[
        bool,
        typer.Option("--unset", help="Undo it, whichever service it was for"),
    ] = False,
    shell: Annotated[
        Shell | None,
        typer.Option("--shell", help="Shell to write for. Default: that of $SHELL"),
    ] = None,
    config: CONFIG_OPTION = None,
) -> None:
    """
    Print what sets up a terminal to use a service by hand.

    Have the shell evaluate it, and the tool of the service (rclone, gh, psql, ...) uses
    the configuration and the account that nbkp does:

        eval "$(nbkp services env my-cloud)"

    In fish: nbkp services env my-cloud | source

    No secret is printed. rclone asks nbkp for its password each time. The other tools
    take theirs from a variable, which the terminal then holds until --unset.
    """
    runtime = runtime_of(ctx)
    written_for = shell or find_shell(runtime.environ)
    if written_for is None:
        fail(UNKNOWN_SHELL)
    if unset:
        lines = render_undo(written_for, previous_variables(runtime.environ))
        if not lines:
            typer.echo(NOTHING_TO_UNDO, err=True)
    elif service is None:
        fail(NO_SERVICE, 2)
    else:
        lines = _render_service(runtime, service, written_for, config)
    typer.echo(lines, nl=False)
    if lines and runtime.is_terminal():
        command = Invocation.of(config).command(
            *("services", "env"),
            *([service] if service is not None else []),
            *(["--unset"] if unset else []),
            *(["--shell", shell] if shell is not None else []),
        )
        typer.echo(format_eval_hint(written_for, command), err=True)


def _render_service(
    runtime: Runtime,
    name: str,
    shell: Shell,
    config_dir: Path | None,
) -> str:
    cfg = load_config_or_exit(runtime, config_dir, syncs=SyncsFile.OPTIONAL)
    variables = build_variables(service_or_exit(cfg, name), runtime.home())
    if is_prefetchable(cfg.credential_provider):
        # A shell goes on after a `$(...)` that failed, with an empty secret. Found
        # here, nothing is printed, so nothing is set.
        credential_fn = runtime.credential_fn(cfg, without_previous(runtime.environ))
        try:
            for credential_id in credential_ids_in(variables):
                credential_fn(credential_id)
        except CredentialError as e:
            fail(credential_error_message(e))
    return render_setup(
        shell,
        variables,
        previous_variables(runtime.environ),
        get_secret_command(runtime, config_dir),
    )
