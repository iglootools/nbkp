"""The ``nbkp chaos start`` command."""

import typer
from rich.console import Console

from nbkp.chaos.cli.options import LAYOUT_OPTION, ON_OPTION
from nbkp.chaos.cli.session import errors_reported, folder_of, run_options
from nbkp.chaos.layouts import HostKind, Layout
from nbkp.chaos.output import format_started
from nbkp.cliwiring.runtime import runtime_of
lazy from nbkp.chaos.lab import config_dir
lazy from nbkp.chaos.setup import Setup


def start_cmd(
    ctx: typer.Context,
    on: ON_OPTION = HostKind.DOCKER,
    layout: LAYOUT_OPTION = Layout.LUKS,
) -> None:
    """
    Make a throwaway host with a drive, and back up to it once.

    The drive is an image file on that host. No drive of yours is touched, and your
    config is not read. It stays until `nbkp chaos stop`.
    """
    runtime = runtime_of(ctx)
    with errors_reported():
        with Console(stderr=True).status("Starting a host, which takes a minute"):
            setup = Setup.start(
                folder_of(runtime),
                on,
                layout,
                run_options(runtime),
                runtime,
            )
        Console().print(format_started(config_dir(setup.folder)), soft_wrap=True)
