"""The lines that a shell evaluates to set up a terminal for a service, or undo it."""

import shlex
from collections.abc import Mapping, Sequence
from enum import StrEnum, auto
from pathlib import PurePath

from nbkp.services.environment import (
    SERVICE_VARIABLES,
    Secret,
    SecretCommand,
    Variables,
    format_rclone_command,
)


class Shell(StrEnum):
    """A shell whose syntax nbkp writes."""

    BASH = auto()
    ZSH = auto()
    FISH = auto()


_SHELLS: Mapping[str, Shell] = {
    **{shell.value: shell for shell in Shell},
    # They read what bash does, as far as these lines go.
    "sh": Shell.BASH,
    "dash": Shell.BASH,
    "ksh": Shell.BASH,
}


def find_shell(environ: Mapping[str, str]) -> Shell | None:
    """Return the user's login shell, or ``None`` when nbkp does not know it."""
    return _SHELLS.get(PurePath(environ.get("SHELL", "")).name)


def render_setup(
    shell: Shell,
    variables: Variables,
    previous: Sequence[str],
    get_secret_command: Sequence[str],
) -> str:
    """
    Return the lines that set *variables*, and unset the *previous* ones first.

    They hold no secret: the shell runs *get_secret_command*, which prints the secret
    whose id is added to it.
    """
    return _join(
        [
            *_unset_lines(shell, previous),
            *(
                _set_line(shell, name, value, get_secret_command)
                for name, value in variables.items()
            ),
            _export_line(shell, SERVICE_VARIABLES, _quote(shell, ",".join(variables))),
        ],
    )


def render_undo(shell: Shell, previous: Sequence[str]) -> str:
    """Return the lines that unset the *previous* variables, "" when there are none."""
    return (
        _join(_unset_lines(shell, [*previous, SERVICE_VARIABLES])) if previous else ""
    )


def _join(lines: Sequence[str]) -> str:
    # The semicolons are for an `eval` without quotes, which gets them as one line.
    return "".join(f"{line};\n" for line in lines)


def _unset_lines(shell: Shell, names: Sequence[str]) -> list[str]:
    unset = "set -e" if shell is Shell.FISH else "unset"
    return [f"{unset} {name}" for name in names]


def _set_line(
    shell: Shell,
    name: str,
    value: str | Secret | SecretCommand,
    get_secret_command: Sequence[str],
) -> str:
    match value:
        case str():
            return _export_line(shell, name, _quote(shell, value))
        case SecretCommand(credential_id=credential_id):
            command = format_rclone_command([*get_secret_command, credential_id])
            return _export_line(shell, name, _quote(shell, command))
        case Secret(credential_id=credential_id):
            command = " ".join(
                _quote(shell, arg) for arg in [*get_secret_command, credential_id]
            )
            return _export_line(
                shell,
                name,
                # fish would make a list of the lines of a secret.
                f"({command} | string collect)"
                if shell is Shell.FISH
                else f'"$({command})"',
            )


def _export_line(shell: Shell, name: str, quoted: str) -> str:
    return (
        f"set -gx {name} {quoted}" if shell is Shell.FISH else f"export {name}={quoted}"
    )


def _quote(shell: Shell, text: str) -> str:
    if shell is Shell.FISH:
        escaped = text.replace("\\", "\\\\").replace("'", "\\'")
        return f"'{escaped}'"
    else:
        return shlex.quote(text)
