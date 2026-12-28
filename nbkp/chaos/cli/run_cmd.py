"""The ``nbkp chaos run`` command."""

from typing import Annotated

import typer
from rich.console import Console

from nbkp.chaos.cli.options import LAYOUT_OPTION, ON_OPTION
from nbkp.chaos.cli.session import (
    errors_reported,
    folder_of,
    load_lab,
    run_options,
)
from nbkp.chaos.layouts import HostKind, Layout
from nbkp.chaos.output import format_verdict
from nbkp.cliwiring.config import require_known
from nbkp.cliwiring.output_format import OutputFormat
from nbkp.cliwiring.runtime import runtime_of
lazy from nbkp.chaos.faults import FAULTS
lazy from nbkp.chaos.setup import Setup


def run_cmd(
    ctx: typer.Context,
    faults: Annotated[
        list[str] | None,
        typer.Argument(
            metavar="[FAULT]...",
            help="What to break, by the name of its command. Default: everything",
        ),
    ] = None,
    on: ON_OPTION = HostKind.DOCKER,
    layout: LAYOUT_OPTION = Layout.LUKS,
) -> None:
    """
    Start, cause each fault, verify and repair it, and stop.

    After each repair, a backup has to succeed again. Exits with code 1 when nbkp did
    something else than it should.
    """
    require_known(
        "fault",
        [name for name in faults or [] if name not in FAULTS],
        FAULTS,
        OutputFormat.HUMAN,
    )
    names = faults or [n for n, fault in FAULTS.items() if fault.applies_to(layout)]
    runtime = runtime_of(ctx)
    console = Console()
    with errors_reported(), console.status("Starting a host") as status:
        folder = folder_of(runtime)
        setup = Setup.start(folder, on, layout, run_options(runtime), runtime)
        passed = True
        try:
            lab = load_lab(runtime)
            for name in names:
                status.update(f"Breaking the drive: {name}")
                broken = setup.cause(name, lab)
                taken = broken.verify(lab)
                console.print(format_verdict(name, taken))
                repaired = broken.repair(lab).verify(lab)
                console.print(format_verdict(f"{name}, repaired", repaired))
                passed = passed and taken.passed and repaired.passed
        finally:
            setup.stop()
        if not passed:
            raise typer.Exit(1)
