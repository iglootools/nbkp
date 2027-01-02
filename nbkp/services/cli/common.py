"""What ``services env`` and ``services exec`` share."""

from pathlib import Path
from typing import NoReturn

import typer

from nbkp.cliwiring.completion import complete_names
from nbkp.cliwiring.config import require_known
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import Config, Service, SyncsFile
from nbkp.services import Variables, build_variables, find_only_host, find_repository
from nbkp.services.output import format_options_note, format_remote_only

complete_services = complete_names(
    lambda config, _: config.services,
    syncs=SyncsFile.OPTIONAL,
)


def fail(message: str, code: int = 1) -> NoReturn:
    """Report *message* as an error and exit with *code*."""
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(code)


def service_or_exit(config: Config, name: str) -> Service:
    """
    Return the service *name*, and say what its tool needs beside the environment.

    Exits 2 when the config has no such service, 1 when it is for a remote host alone.
    """
    service = next((s for slug, s in config.services.items() if slug == name), None)
    if service is None:
        require_known("service", [name], config.services, OutputFormat.HUMAN)
        raise typer.Exit(2)
    host = find_only_host(config, service.slug)
    if host is not None:
        fail(format_remote_only(service.slug, host))
    note = format_options_note(service)
    if note is not None:
        typer.echo(f"Note: {note}", err=True)
    return service


def variables_or_exit(runtime: Runtime, config: Config, name: str) -> Variables:
    """Return what the tool of the service *name* needs, or exit as above."""
    service = service_or_exit(config, name)
    return build_variables(
        service,
        runtime.home(),
        repository=find_repository(config, service.slug),
    )


def get_secret_command(runtime: Runtime, config_dir: Path | None) -> list[str]:
    """Return the command that prints a secret of this config, less the secret's id."""
    return [
        runtime.own_program(),
        "credentials",
        "get",
        *(["--config", str(config_dir)] if config_dir is not None else []),
        # An id may start with a dash.
        "--",
    ]
