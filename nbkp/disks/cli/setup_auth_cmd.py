"""The ``nbkp disks setup-auth`` command."""

import hashlib
import shlex
from collections.abc import Callable
from typing import Annotated, Never

import typer
from rich.console import Console
from rich.rule import Rule
from rich.syntax import Syntax
from rich.text import Text

from nbkp.cliwiring.config import (
    dialed_endpoints_or_exit,
    load_config_or_exit,
    require_known,
    resolve_endpoints,
)
from nbkp.cliwiring.options import CONFIG_OPTION, OUTPUT_OPTION
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.runtime import runtime_of
from nbkp.config import SyncsFile
from nbkp.disks import (
    Distro,
    SetupStep,
    Snippet,
    UdisksHost,
    generate_setup_script,
    setup_steps,
    udisks_hosts,
)
from nbkp.disks.cli.setup_copy import FILE_NAME, CopyError, copy_script
from nbkp.paste import (
    EXPIRY_DAYS,
    SERVICE,
    UploadError,
    UploadFn,
    encrypt_text,
)

_PUBLIC = (
    f"The script is public for {EXPIRY_DAYS} day. Read it, then run this on {{host}}:"
)
_ENCRYPTED = "The script is encrypted, and this command has the key. Run it on {host}:"
_COPIED = f"The script is on {{host}}, in ~/{FILE_NAME}. Read it, then run this here:"


def setup_auth_cmd(
    ctx: typer.Context,
    *,
    config: CONFIG_OPTION = None,
    host: Annotated[
        str | None,
        typer.Option(
            "--host",
            "-H",
            help=(
                "Host to set up: the slug of one of its SSH endpoints, or"
                " `localhost`. Default: all of them. Required to save a script to a"
                " file when the volumes are on several hosts"
            ),
        ),
    ] = None,
    users: Annotated[
        list[str] | None,
        typer.Option(
            "--user",
            "-u",
            metavar="HOST=USER",
            help=(
                "System user the polkit rule of a host authorizes, such as"
                " `nas=nbkp`. Repeat it for other hosts. Default: the user nbkp is"
                " on the host, which is that of the SSH endpoint, or the current user"
            ),
        ),
    ] = None,
    distro: Annotated[
        Distro | None,
        typer.Option(
            "--distro",
            help=(
                "Linux distribution of the host, or the one it derives from. Default:"
                " show the commands of each, and let the script find out on the host"
            ),
        ),
    ] = None,
    script: Annotated[
        bool,
        typer.Option("--script", help="Print a shell script that sets up each host"),
    ] = False,
    upload: Annotated[
        bool,
        typer.Option(
            "--upload",
            help=(
                f"Upload that script to {SERVICE}, and print a command for each host"
                " that downloads and runs it. Anyone with the address can read it, for"
                f" {EXPIRY_DAYS} day. It holds the name of the backup user"
            ),
        ),
    ] = False,
    encrypt: Annotated[
        bool,
        typer.Option(
            "--encrypt",
            help=(
                "With --upload, encrypt the script first. Only the printed command has"
                " the key. The host needs `openssl`"
            ),
        ),
    ] = False,
    copy: Annotated[
        bool,
        typer.Option(
            "--copy",
            help=(
                "Copy that script to each host over SSH, and print the command that"
                " runs it there. No other service sees it"
            ),
        ),
    ] = False,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
) -> None:
    """Show how to set up each host for udisks to mount its volumes."""
    _require_one_way(script=script, upload=upload, encrypt=encrypt, copy=copy)
    runtime = runtime_of(ctx)
    ssh_config = runtime.ssh_config_path()
    cfg = load_config_or_exit(runtime, config, output, syncs=SyncsFile.OPTIONAL)
    endpoints = dialed_endpoints_or_exit(
        cfg,
        output,
        ssh_config_path=ssh_config,
    )
    chosen = _choose(
        udisks_hosts(cfg, endpoints, runtime.local_user()),
        host,
        users or [],
        output,
    )
    if (
        script
        and output is OutputFormat.HUMAN
        and len(chosen) > 1
        and not runtime.is_terminal()
    ):
        # In one file, they would set up a single machine with what all of them need.
        names = ", ".join(h.name for h in chosen)
        message = f"a file can hold the script of one host. Choose it with -H: {names}"
        raise typer.BadParameter(message)
    resolved = (
        resolve_endpoints(cfg, None, None, None, output, ssh_config_path=ssh_config)
        if copy
        else {}
    )
    if output is OutputFormat.HUMAN and not chosen:
        typer.echo("No volume uses the udisks mount engine.", err=True)

    def command_of(chosen_host: UdisksHost) -> str:
        setup = generate_setup_script(chosen_host, distro)
        try:
            return (
                copy_script(chosen_host, setup, resolved, run=runtime.run)
                if copy
                else _upload(setup, runtime.upload, encrypt=encrypt)
            )
        except (CopyError, UploadError) as e:
            _exit_on_failed_delivery(e, chosen_host, output)

    match output:
        case OutputFormat.JSON:
            echo_json(
                {
                    "hosts": [
                        _host_json(h, distro, command_of(h) if upload or copy else None)
                        for h in chosen
                    ],
                },
            )
        case OutputFormat.HUMAN if script:
            _print_scripts(chosen, distro, is_terminal=runtime.is_terminal())
        case OutputFormat.HUMAN if copy:
            _print_commands(chosen, command_of, _COPIED)
        case OutputFormat.HUMAN if upload:
            _print_commands(chosen, command_of, _ENCRYPTED if encrypt else _PUBLIC)
        case OutputFormat.HUMAN:
            _print_steps(chosen, distro)


def _require_one_way(*, script: bool, upload: bool, encrypt: bool, copy: bool) -> None:
    if [script, upload, copy].count(True) > 1:
        message = "--script, --upload and --copy exclude each other"
        raise typer.BadParameter(message)
    if encrypt and not upload:
        message = "--encrypt goes with --upload"
        raise typer.BadParameter(message)


def _choose(
    hosts: list[UdisksHost],
    host: str | None,
    users: list[str],
    output: OutputFormat,
) -> list[UdisksHost]:
    """Return the hosts to show, with the users that the options give them."""
    given = [_parse_user(value) for value in users]
    named = [*([host] if host is not None else []), *(name for name, _ in given)]
    known = [name for h in hosts for name in h.names]
    unknown = [name for name in named if name not in known]
    require_known("host", unknown, known, output)
    return [
        _with_given_user(h, given) for h in hosts if host is None or host in h.names
    ]


def _parse_user(value: str) -> tuple[str, str]:
    """Return the host and the user of a ``--user`` value."""
    host, _, user = value.partition("=")
    if not host or not user:
        message = f"'{value}' is not HOST=USER, such as nas=nbkp"
        raise typer.BadParameter(message, param_hint="--user")
    return host, user


def _with_given_user(host: UdisksHost, given: list[tuple[str, str]]) -> UdisksHost:
    """Return *host* with the user that ``--user`` gives it, if any."""
    # A set, as the host can be given by several of its names.
    match sorted({user for name, user in given if name in host.names}):
        case []:
            return host
        case [user]:
            return host.with_user(user)
        case several:
            message = f"{host.name} is given several users: {', '.join(several)}"
            raise typer.BadParameter(message, param_hint="--user")


def _host_json(
    host: UdisksHost,
    distro: Distro | None,
    command: str | None,
) -> dict[str, object]:
    block = host.polkit_block()
    return {
        "host": host.name,
        "ssh_endpoints": list(host.endpoints),
        "users": list(host.grants),
        "rules": [{"name": block.name, "path": block.path, "content": block.content}],
        "script": generate_setup_script(host, distro),
        "command": command,
    }


def _upload(script: str, upload: UploadFn, *, encrypt: bool) -> str:
    """Upload *script*, and return the command that runs it on its host."""
    content, key = encrypt_text(script) if encrypt else (script, None)
    url = shlex.quote(upload(content))
    fetch = (
        f'curl -fsSL {url} -o "$f"'
        if key is None
        else f"curl -fsSL {url} | openssl enc -d -aes-256-cbc -pbkdf2 -a"
        f' -pass pass:{key} -out "$f"'
    )
    digest = hashlib.sha256(script.encode()).hexdigest()
    # Checked, as anyone who runs the service could change what it serves.
    return (
        f"f=$(mktemp) && {fetch}"
        f' && echo "{digest}  $f" | sha256sum -c - && sudo sh "$f"'
    )


def _exit_on_failed_delivery(
    error: CopyError | UploadError,
    host: UdisksHost,
    output: OutputFormat,
) -> Never:
    match error:
        case CopyError():
            reason, message = "copy-failed", f"copy the script to {host.name}"
        case UploadError():
            reason, message = "upload-failed", f"upload the script to {SERVICE}"
    message = f"could not {message}: {error}"
    match output:
        case OutputFormat.JSON:
            echo_json({"error": {"reason": reason, "message": message}})
        case OutputFormat.HUMAN:
            hint = "Use --script to copy it yourself."
            typer.echo(f"Error: {message}. {hint}", err=True)
    raise typer.Exit(1) from error


def _print_scripts(
    hosts: list[UdisksHost],
    distro: Distro | None,
    *,
    is_terminal: bool,
) -> None:
    console = Console()
    for host in hosts:
        script = generate_setup_script(host, distro)
        if is_terminal:
            _print_heading(console, host)
            _print_snippet(console, Snippet(script))
            console.print()
        else:
            typer.echo(script, nl=False)


def _print_commands(
    hosts: list[UdisksHost],
    command_of: Callable[[UdisksHost], str],
    explanation: str,
) -> None:
    # Each as soon as it is there, so that a later failure loses none.
    for host in hosts:
        command = command_of(host)
        typer.echo(explanation.format(host=host.name), err=True)
        typer.echo(command)


def _print_heading(console: Console, host: UdisksHost) -> None:
    console.print(Rule(Text(host.name, style="bold"), align="left"))


def _print_steps(hosts: list[UdisksHost], distro: Distro | None) -> None:
    console = Console()
    for host in hosts:
        _print_heading(console, host)
        for number, step in enumerate(setup_steps(host, distro), start=1):
            _print_step(console, number, step)
        console.print()
    if hosts:
        console.print(
            "To do it all at once, add --script for a shell script, --copy to copy it"
            " to the host, or --upload for a command that downloads and runs it.",
        )


def _print_step(console: Console, number: int, step: SetupStep) -> None:
    console.print()
    console.print(Text(f"{number}. {step.title}", style="bold"))
    console.print(Text(step.why, style="dim"))
    for snippet in step.snippets:
        console.print()
        _print_snippet(console, snippet)


def _print_snippet(console: Console, snippet: Snippet) -> None:
    if snippet.path is not None:
        console.print(Text.assemble("Write this to ", (snippet.path, "bold"), ":"))
    if snippet.note is not None:
        console.print(Text(snippet.note))
    # Neither indented, boxed nor wrapped, so that it can be copied as it is.
    code = Syntax("", snippet.language, theme="ansi_dark").highlight(snippet.code)
    code.rstrip()
    console.print(code, soft_wrap=True)
