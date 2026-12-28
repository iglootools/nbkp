"""The ``nbkp hosts setup`` command."""

import typer
from rich.console import Console
from rich.text import Text

from nbkp.cliwiring.options import CONFIG_OPTION, OUTPUT_OPTION
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.runtime import runtime_of
from nbkp.cliwiring.scripts import print_code, print_host
from nbkp.hosts import SetupStep, Snippet
from nbkp.hosts.cli.options import (
    DISTRO_OPTION,
    HOST_OPTION,
    INSTALL_APPS_OPTION,
    USER_OPTION,
    WITH_CONSOLE_HELPERS_OPTION,
    WITH_DRIVE_TOOLS_OPTION,
    WRITE_CONF_OPTION,
)
from nbkp.hosts.cli.setups import (
    Setup,
    Wanted,
    choose_setups,
    print_notes,
    print_setups_json,
)


def setup_cmd(
    ctx: typer.Context,
    *,
    config: CONFIG_OPTION = None,
    host: HOST_OPTION = None,
    users: USER_OPTION = None,
    distro: DISTRO_OPTION = None,
    install_apps: INSTALL_APPS_OPTION = True,
    write_conf: WRITE_CONF_OPTION = True,
    with_drive_tools: WITH_DRIVE_TOOLS_OPTION = False,
    with_console_helpers: WITH_CONSOLE_HELPERS_OPTION = False,
    output: OUTPUT_OPTION = OutputFormat.HUMAN,
) -> None:
    """Show how to set up each Linux host, step by step. Changes nothing there."""
    runtime = runtime_of(ctx)
    setups = choose_setups(
        runtime,
        config,
        output,
        Wanted(
            host=host,
            users=users,
            distro=distro,
            install_apps=install_apps,
            write_conf=write_conf,
            with_drive_tools=with_drive_tools,
            with_console_helpers=with_console_helpers,
        ),
    )
    match output:
        case OutputFormat.JSON:
            print_setups_json(setups)
        case OutputFormat.HUMAN:
            _print_steps(setups.ready)
            print_notes(setups)


def _print_steps(setups: list[Setup]) -> None:
    console = Console()
    for setup in setups:
        print_host(console, setup.host.name)
        for number, step in enumerate(setup.steps(), start=1):
            _print_step(console, number, step)
        console.print()
    if setups:
        console.print(
            "To do it all at once, 'nbkp hosts setup-script' writes a shell script.",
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
    print_code(console, snippet.code, snippet.language)
