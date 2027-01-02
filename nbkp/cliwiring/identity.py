"""Refusing a lock that is not the one of the config, for every command that uses it."""

from pathlib import Path

import typer

from nbkp.cliwiring.errors import exit_on_error
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.config import Config
from nbkp.identity.lock_handler import read_leftovers
from nbkp.identity.output.lock import leftovers_json, leftovers_message
from nbkp.lockfile import LockFileError


def exit_on_leftovers(
    lock_file: Path,
    cfg: Config,
    output: OutputFormat,
    *,
    only_warn: bool = False,
) -> None:
    """
    Exit when the lock has what *cfg* does not, before any drive is mounted.

    With *only_warn*, say so on stderr and go on, for a command that changes nothing.
    Exit too when nothing can read the file.
    """
    try:
        left = read_leftovers(lock_file, cfg)
    except LockFileError as e:
        exit_on_error(e, output)
    if not left:
        return
    message = leftovers_message(left)
    if only_warn:
        typer.echo(f"Warning: {message}", err=True)
        return
    match output:
        case OutputFormat.JSON:
            detail = {"reason": "lock-has-leftovers", "message": message}
            echo_json({"error": {**detail, "left": leftovers_json(left)}})
        case OutputFormat.HUMAN:
            typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(1)
