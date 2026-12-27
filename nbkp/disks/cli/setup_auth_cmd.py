"""The ``nbkp disks setup-auth`` command."""

import hashlib
import shlex
from collections.abc import Callable, Collection, Mapping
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
from nbkp.disks import (
    ALL_PARTS,
    BackupTools,
    Distro,
    SetupPart,
    SetupStep,
    Snippet,
    UdisksHost,
    generate_setup_script,
    setup_steps,
    udisks_hosts,
    volumes_on,
)
from nbkp.disks.cli.setup_copy import FILE_NAME, CopyError, copy_script
from nbkp.paste import (
    EXPIRY_DAYS,
    SERVICE,
    UploadError,
    UploadFn,
    encrypt_text,
)
from nbkp.preflight import backup_tools_on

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
                " `nas=backup`. Repeat it for other hosts. Default: the user nbkp is"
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
    install_apps: Annotated[
        bool,
        typer.Option(
            "--install-apps",
            help=(
                "Only install the packages: udisks, and the tools that the syncs of the"
                " host run, such as rsync. Default: this and --write-conf"
            ),
        ),
    ] = False,
    write_conf: Annotated[
        bool,
        typer.Option(
            "--write-conf",
            help=(
                "Only write the configuration: the polkit rule, and what udisks needs"
                " for some volumes. The packages must be there already"
            ),
        ),
    ] = False,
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
    """Show how to set up each host whose volumes udisks mounts."""
    _require_one_way(script=script, upload=upload, encrypt=encrypt, copy=copy)
    runtime = runtime_of(ctx)
    ssh_config = runtime.ssh_config_path()
    cfg = load_config_or_exit(runtime, config, output)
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
    if script and output is OutputFormat.HUMAN and not runtime.is_terminal():
        _require_one_host(chosen)
    resolved = (
        resolve_endpoints(cfg, None, None, None, output, ssh_config_path=ssh_config)
        if copy
        else {}
    )
    parts = _parts(install_apps=install_apps, write_conf=write_conf)
    tools = {h.name: backup_tools_on(cfg, volumes_on(h, cfg)) for h in chosen}

    def script_of(chosen_host: UdisksHost) -> str:
        return generate_setup_script(
            chosen_host,
            distro,
            parts=parts,
            tools=tools[chosen_host.name],
        )

    def command_of(chosen_host: UdisksHost) -> str:
        try:
            return (
                copy_script(
                    chosen_host,
                    script_of(chosen_host),
                    resolved,
                    run=runtime.run,
                )
                if copy
                else _upload(script_of(chosen_host), runtime.upload, encrypt=encrypt)
            )
        except (CopyError, UploadError) as e:
            _exit_on_failed_delivery(e, chosen_host, output)

    match output:
        case OutputFormat.JSON:
            echo_json(
                {
                    "hosts": [
                        _host_json(
                            h,
                            tools[h.name],
                            script_of(h),
                            command_of(h) if upload or copy else None,
                        )
                        for h in chosen
                    ],
                },
            )
        case OutputFormat.HUMAN if script:
            _print_scripts(chosen, script_of, is_terminal=runtime.is_terminal())
        case OutputFormat.HUMAN if copy:
            _print_commands(chosen, command_of, _COPIED)
        case OutputFormat.HUMAN if upload:
            _print_commands(chosen, command_of, _ENCRYPTED if encrypt else _PUBLIC)
        case OutputFormat.HUMAN:
            _print_steps(
                chosen,
                lambda h: setup_steps(h, distro, parts=parts, tools=tools[h.name]),
            )
    if output is OutputFormat.HUMAN:
        _print_notes(tools, parts)


def _parts(*, install_apps: bool, write_conf: bool) -> frozenset[SetupPart]:
    """Return the parts of the setup the options choose, all of them without any."""
    match install_apps, write_conf:
        case True, False:
            return frozenset({SetupPart.APPS})
        case False, True:
            return frozenset({SetupPart.CONF})
        case _:
            return ALL_PARTS


def _require_one_way(*, script: bool, upload: bool, encrypt: bool, copy: bool) -> None:
    if [script, upload, copy].count(True) > 1:
        message = "--script, --upload and --copy exclude each other"
        raise typer.BadParameter(message)
    if encrypt and not upload:
        message = "--encrypt goes with --upload"
        raise typer.BadParameter(message)


def _require_one_host(hosts: list[UdisksHost]) -> None:
    """Refuse to write the scripts of several *hosts* to one file."""
    # It would set up a single machine with what all of them need.
    if len(hosts) > 1:
        names = ", ".join(h.name for h in hosts)
        message = f"a file can hold the script of one host. Choose it with -H: {names}"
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
        message = f"'{value}' is not HOST=USER, such as nas=backup"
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
    tools: BackupTools,
    script: str,
    command: str | None,
) -> dict[str, object]:
    block = host.polkit_block()
    return {
        "host": host.name,
        "ssh_endpoints": list(host.endpoints),
        "users": list(host.grants),
        "rules": [{"name": block.name, "path": block.path, "content": block.content}],
        "unpackaged_programs": list(tools.unpackaged),
        "script": script,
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
    script_of: Callable[[UdisksHost], str],
    *,
    is_terminal: bool,
) -> None:
    console = Console()
    for host in hosts:
        script = script_of(host)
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


def _print_notes(
    tools: Mapping[str, BackupTools],
    parts: Collection[SetupPart],
) -> None:
    """Say that there is no host, or what each needs that nbkp cannot install."""
    if not tools:
        typer.echo("No volume uses the udisks mount engine.", err=True)
    for name, needed in tools.items():
        if needed.unpackaged and SetupPart.APPS in parts:
            programs = ", ".join(needed.unpackaged)
            typer.echo(
                f"Also make sure that {name} has these, which nbkp knows no package"
                f" for: {programs}",
                err=True,
            )


def _print_steps(
    hosts: list[UdisksHost],
    steps_of: Callable[[UdisksHost], list[SetupStep]],
) -> None:
    console = Console()
    for host in hosts:
        _print_heading(console, host)
        for number, step in enumerate(steps_of(host), start=1):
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
