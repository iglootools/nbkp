"""The ``nbkp disks setup-auth`` command."""

from typing import Annotated

import typer
from rich.console import Console
from rich.rule import Rule
from rich.syntax import Syntax
from rich.text import Text

from nbkp.cliwiring.config import (
    dialed_endpoints_or_exit,
    load_config_or_exit,
    require_known,
)
from nbkp.cliwiring.options import CONFIG_OPTION, OUTPUT_OPTION
from nbkp.cliwiring.output_format import OutputFormat, echo_json
from nbkp.cliwiring.runtime import runtime_of
from nbkp.disks import (
    Distro,
    SetupStep,
    Snippet,
    UdisksHost,
    setup_steps,
    udisks_hosts,
)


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
                " `localhost`. Default: all of them"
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
                " show the commands of each"
            ),
        ),
    ] = None,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
) -> None:
    """Show how to set up each host for udisks to mount its volumes."""
    runtime = runtime_of(ctx)
    cfg = load_config_or_exit(runtime, config, output)
    endpoints = dialed_endpoints_or_exit(
        cfg,
        output,
        ssh_config_path=runtime.ssh_config_path(),
    )
    hosts = udisks_hosts(cfg, endpoints, runtime.local_user())
    given = [_parse_user(value) for value in users or []]
    named = [*([host] if host is not None else []), *(name for name, _ in given)]
    known = [name for h in hosts for name in h.names]
    unknown = [name for name in named if name not in known]
    require_known("host", unknown, known, output)
    chosen = [
        _with_given_user(h, given) for h in hosts if host is None or host in h.names
    ]
    if output is OutputFormat.HUMAN and not chosen:
        typer.echo("No volume uses the udisks mount engine.", err=True)

    match output:
        case OutputFormat.JSON:
            echo_json({"hosts": [_host_json(h) for h in chosen]})
        case OutputFormat.HUMAN:
            _print_steps(chosen, distro)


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


def _host_json(host: UdisksHost) -> dict[str, object]:
    block = host.polkit_block()
    return {
        "host": host.name,
        "ssh_endpoints": list(host.endpoints),
        "users": list(host.grants),
        "rules": [{"name": block.name, "path": block.path, "content": block.content}],
    }


def _print_heading(console: Console, host: UdisksHost) -> None:
    console.print(Rule(Text(host.name, style="bold"), align="left"))


def _print_steps(hosts: list[UdisksHost], distro: Distro | None) -> None:
    console = Console()
    for host in hosts:
        _print_heading(console, host)
        for number, step in enumerate(setup_steps(host, distro), start=1):
            _print_step(console, number, step)
        console.print()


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
