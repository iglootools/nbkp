"""
Report the errors every command can meet, and exit with their code.

The shared CLI guidelines ask for one function that renders the errors any
command can meet (an invalid config, an option naming nothing the config
defines, a run lock held elsewhere) and picks their exit code:
:func:`exit_on_error`. A command catches only the errors of its own operation.
"""

from collections.abc import Collection, Sequence
from typing import NoReturn

import typer
from rich.console import Console

from nbkp.cliwiring.output import (
    NO_IN_PLACE_SNAPSHOTS,
    format_lock_file_error,
    format_run_lock_error,
    format_unknown_names,
)
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.config import ConfigError
from nbkp.config.output import config_error_json, format_config_error
from nbkp.kebab import kebab
from nbkp.lockfile import LockFileError, LockFileErrorKind
from nbkp.runlock import RunLockError


class UnknownNamesError(ValueError):
    """
    An option names a *kind* of thing the config does not define.

    *kind* is ``sync``, ``source``, ``volume``, ``location``, ``service`` or
    ``credential``; *unknown* the values that name nothing, and *known* the names
    the config defines.
    """

    def __init__(
        self,
        kind: str,
        unknown: Sequence[str],
        known: Collection[str],
    ) -> None:
        """Build the error from the kind of name, the unknown ones and the known."""
        super().__init__(f"unknown-{kind}: {', '.join(unknown)}")
        self.kind = kind
        self.unknown = tuple(unknown)
        self.known = tuple(known)


class NoInPlaceSnapshotsError(ValueError):
    """A command is about the in-place snapshots, and the config asks for none."""


type CommonError = (
    ConfigError
    | UnknownNamesError
    | NoInPlaceSnapshotsError
    | RunLockError
    | LockFileError
)


def exit_code_of(e: CommonError) -> int:
    """
    Return the exit code for *e*.

    2 for a configuration or usage error, 1 for a lock another command holds or a file
    that cannot be written.
    """
    match e:
        case ConfigError() | UnknownNamesError() | NoInPlaceSnapshotsError():
            return 2
        case LockFileError() if e.kind is not LockFileErrorKind.UNWRITABLE:
            return 2
        case RunLockError() | LockFileError():
            return 1


def print_error(e: CommonError, output: OutputFormat, *, only_mounting: bool) -> None:
    """
    Report *e* in the command's output format.

    A JSON ``{"error": ...}`` object on stdout for ``-o json``, so scripted callers
    can still parse the output, else text on stderr. *only_mounting* says the
    command needs the run lock only to mount.
    """
    match output:
        case OutputFormat.JSON:
            echo_json(_error_json(e, only_mounting=only_mounting))
        case OutputFormat.HUMAN:
            _print_human(e, only_mounting=only_mounting)


def exit_on_error(
    e: CommonError,
    output: OutputFormat,
    *,
    only_mounting: bool = False,
) -> NoReturn:
    """Report *e* as :func:`print_error` does, then exit with its code."""
    print_error(e, output, only_mounting=only_mounting)
    raise typer.Exit(exit_code_of(e))


def _print_human(e: CommonError, *, only_mounting: bool) -> None:
    match e:
        case ConfigError():
            Console(stderr=True).print(format_config_error(e))
        case UnknownNamesError():
            message = format_unknown_names(e.kind, e.unknown, e.known)
            typer.echo(f"Error: {message}", err=True)
        case NoInPlaceSnapshotsError():
            typer.echo(f"Error: {NO_IN_PLACE_SNAPSHOTS}", err=True)
        case RunLockError():
            message = format_run_lock_error(e, only_mounting=only_mounting)
            typer.echo(f"Error: {message}", err=True)
        case LockFileError():
            typer.echo(f"Error: {format_lock_file_error(e)}", err=True)


def _error_json(e: CommonError, *, only_mounting: bool) -> dict[str, object]:
    match e:
        case ConfigError():
            return dict(config_error_json(e))
        case UnknownNamesError():
            return {
                "error": {
                    "reason": f"unknown-{e.kind}",
                    "message": format_unknown_names(e.kind, e.unknown, e.known),
                    "names": list(e.unknown),
                },
            }
        case NoInPlaceSnapshotsError():
            return {
                "error": {
                    "reason": "no-in-place-snapshots",
                    "message": NO_IN_PLACE_SNAPSHOTS,
                },
            }
        case RunLockError():
            return {
                "error": {
                    "reason": e.kind,
                    "message": format_run_lock_error(e, only_mounting=only_mounting),
                    "lock_path": str(e.path),
                },
            }
        case LockFileError():
            return {
                "error": {
                    "reason": f"lock-file-{kebab(e.kind)}",
                    "message": format_lock_file_error(e),
                    "path": str(e.path),
                },
            }
