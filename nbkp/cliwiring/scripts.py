"""
Handing over a script that nbkp writes and does not run, mostly as it takes root.

The name of a command that does so ends in ``-script``. It prints the script, and its
options say where else to put it.
"""

import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Never

import typer
from rich.console import Console
from rich.rule import Rule
from rich.syntax import Syntax
from rich.text import Text

from nbkp.clipboard import ClipboardError
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import SshEndpointSlug, Volume
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import describe_error, ssh_connection_errors
from nbkp.remote.ssh import ssh_prefix

COPY_OPTION = Annotated[
    bool,
    typer.Option(
        "--copy",
        help=(
            "Copy the script to its host over SSH, and print the command that runs it"
            " there"
        ),
    ),
]
CLIPBOARD_OPTION = Annotated[
    bool,
    typer.Option(
        "--clipboard",
        help="Copy the script to the clipboard of this machine, for one host",
    ),
]


@dataclass(frozen=True)
class HostScript:
    """A script to run on a host."""

    host: SshEndpointSlug
    """The name that the user knows the host by."""
    content: str
    reached_by: Volume
    """A volume of the host, which says how to connect to it."""
    as_root: bool = True
    """Whether it has to run as root. On a Mac, that would only get in the way."""

    @property
    def shell(self) -> str:
        """Return what runs a file with it."""
        return "sudo sh" if self.as_root else "sh"


def require_one_way(**options: bool) -> None:
    """Refuse several of *options*, each a place to put the script."""
    given = [f"--{name}" for name, is_given in options.items() if is_given]
    if len(given) > 1:
        message = f"{' and '.join(given)} exclude each other"
        raise typer.BadParameter(message)


def emit_scripts(
    scripts: Sequence[HostScript],
    file_name: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    copy: bool,
    clipboard: bool,
    choose_with: str,
    runtime: Runtime,
    output: OutputFormat,
) -> dict[SshEndpointSlug, str]:
    """
    Put *scripts* where the options say, and return the command that runs each, by host.

    There is a command only for those copied to their host. *choose_with* is the option
    that chooses the hosts. With JSON, nothing is printed: that is left to the caller.
    """
    is_human = output is OutputFormat.HUMAN
    if copy:
        return _copy_scripts(scripts, file_name, resolved_endpoints, runtime, output)
    if clipboard:
        _require_one(scripts, choose_with)
        for script in scripts:
            _to_clipboard(script, file_name, runtime, output)
    elif is_human and runtime.is_terminal():
        print_scripts(scripts)
    elif is_human:
        _require_one(scripts, choose_with)
        for script in scripts:
            typer.echo(script.content, nl=False)
    return {}


def print_scripts(scripts: Sequence[HostScript]) -> None:
    """Show each script to a person, under the name of its host."""
    console = Console()
    for script in scripts:
        print_host(console, script.host)
        print_code(console, script.content, "bash")
        console.print()


def print_host(console: Console, name: str) -> None:
    """Print the heading of what is about one host."""
    console.print(Rule(Text(name, style="bold"), align="left"))


def print_code(console: Console, content: str, language: str) -> None:
    """Print *content* highlighted, and otherwise as it is, so that it can be copied."""
    # Neither indented, boxed nor wrapped.
    code = Syntax("", language, theme="ansi_dark").highlight(content)
    code.rstrip()
    console.print(code, soft_wrap=True)


def script_failed(
    output: OutputFormat,
    option: str,
    message: str,
    error: Exception,
) -> Never:
    """Report that a script did not get where *option* puts it, and exit."""
    message = f"could not {message}: {error}"
    match output:
        case OutputFormat.JSON:
            echo_json({"error": {"reason": f"{option}-failed", "message": message}})
        case OutputFormat.HUMAN:
            typer.echo(
                f"Error: {message}. Without --{option}, the script is printed.",
                err=True,
            )
    raise typer.Exit(1) from error


def scripts_json(
    scripts: Sequence[HostScript],
    commands: dict[SshEndpointSlug, str],
) -> list[dict[str, object]]:
    """Return the ``-o json`` entries of *scripts*, and the *commands* that run them."""
    return [
        {
            "host": script.host,
            "script": script.content,
            "command": commands.get(script.host),
        }
        for script in scripts
    ]


def _require_one(scripts: Sequence[HostScript], choose_with: str) -> None:
    # Run as one, two scripts would give a host what the other one needs.
    if len(scripts) > 1:
        names = ", ".join(script.host for script in scripts)
        message = (
            f"only the script of one host fits, and there are several: {names}. Choose"
            f" with {choose_with}, or use --copy"
        )
        raise typer.BadParameter(message)


def _to_clipboard(
    script: HostScript,
    file_name: str,
    runtime: Runtime,
    output: OutputFormat,
) -> None:
    try:
        runtime.copy_to_clipboard(script.content)
    except ClipboardError as e:
        script_failed(output, "clipboard", "copy the script to the clipboard", e)
    if output is OutputFormat.HUMAN:
        # Not into the shell itself, which the script would close when it stops.
        typer.echo(
            f"The script for {script.host} is in the clipboard. There, run the first"
            " command, paste, and press Enter then Ctrl-D. Read the file, then run the"
            " second:",
            err=True,
        )
        typer.echo(f"cat >{file_name}\n{script.shell} {file_name}")


def _copy_scripts(
    scripts: Sequence[HostScript],
    file_name: str,
    resolved_endpoints: ResolvedEndpoints,
    runtime: Runtime,
    output: OutputFormat,
) -> dict[SshEndpointSlug, str]:
    commands: dict[SshEndpointSlug, str] = {}
    # Each command as soon as it is there, so that a later failure loses none.
    for script in scripts:
        try:
            command = _copy_script(
                script,
                file_name,
                resolved_endpoints,
                run=runtime.run,
            )
        except _CopyError as e:
            script_failed(output, "copy", f"copy the script to {script.host}", e)
        commands[script.host] = command
        if output is OutputFormat.HUMAN:
            typer.echo(
                f"The script is on {script.host}, in ~/{file_name}. Read it, then run"
                " this here:",
                err=True,
            )
            typer.echo(command)
    return commands


class _CopyError(Exception):
    """The script could not be copied to its host."""


def _copy_script(
    script: HostScript,
    file_name: str,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> str:
    """Write *script* on its host, and return the command for here that runs it."""
    # In the home directory, where nobody else can replace what root then runs.
    write = f'umask 077 && cat >"$HOME/{file_name}"'
    try:
        result = run(
            ["sh", "-c", write],
            script.reached_by,
            resolved_endpoints,
            stdin=script.content,
        )
    except ssh_connection_errors() as e:
        raise _CopyError(describe_error(e)) from e
    if result.returncode != 0:
        raise _CopyError(result.stderr.strip() or f"exit code {result.returncode}")
    match resolved_endpoints.get(script.reached_by.slug):
        case None:
            return f"{script.shell} ~/{file_name}"
        case endpoint:
            # A terminal, for sudo and the script to ask for a password.
            [ssh, *args] = ssh_prefix(endpoint.server, endpoint.proxy_chain)
            return shlex.join([ssh, "-t", *args, f"{script.shell} {file_name}"])
