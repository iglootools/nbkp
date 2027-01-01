"""The `iglootools-nbkp tutorial-graphs` commands."""

import shutil
import subprocess
from typing import Annotated

import typer
from iglootools.api import Mark, marked, say, warn

from iglootools_nbkp.paths import ROOT
from iglootools_nbkp.tutorialgraphs import output, shipping
from iglootools_nbkp.tutorialgraphs.check import ProblemKind, find_problems
from iglootools_nbkp.tutorialgraphs.sections import Layout
from iglootools_nbkp.tutorialgraphs.update import (
    Update,
    UpdateResult,
    plan_updates,
    unknown_configs,
    update_all,
)

_LAYOUT = Layout(ROOT / "docs")

app = typer.Typer(
    help="The backup graphs in the tutorials, as pictures and videos.",
    no_args_is_help=True,
)


@app.command("check")
def check_cmd() -> None:
    """Check that each example has a tutorial, which shows its graph as it is now."""
    problems = find_problems(_LAYOUT)
    for problem in problems:
        warn(output.format_problem(problem, ROOT))
    if any(
        problem.kind in {ProblemKind.NOT_MADE, ProblemKind.OUTDATED}
        for problem in problems
    ):
        warn(f"Make the graphs with `{output.UPDATE_COMMAND}`.")
    if problems:
        raise typer.Exit(1)
    say("The backup graphs of the tutorials are up to date.")


@app.command("update")
def update_cmd(
    configs: Annotated[
        list[str] | None,
        typer.Argument(help="Only these examples; default: every one that changed."),
    ] = None,
    *,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Also make those whose config did not change, after a change of how"
            " nbkp draws the graph.",
        ),
    ] = False,
    ship: Annotated[
        bool,
        typer.Option(
            "--ship",
            help="From main: also commit, open a pull request, and merge it once"
            " green.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", "-n", help="List the graphs to make, and stop."),
    ] = False,
) -> None:
    """
    Make the graphs whose config changed, and show them in the tutorials.

    Needs Chrome, or a browser like it, and gh. Each video is recorded as it plays, then
    uploaded to GitHub, where anybody can see it, for good.
    """
    unknown = unknown_configs(_LAYOUT, configs or ())
    if unknown:
        warn(f"No tutorial shows the graph of {', '.join(unknown)}.")
        raise typer.Exit(2)
    updates = plan_updates(_LAYOUT, configs or (), force=force)
    if not updates:
        say("The backup graphs of the tutorials are up to date.")
        return
    if dry_run:
        say("[dry-run] To record and upload:")
        for update in updates:
            say(f"  {output.format_update(update, ROOT)}")
        return
    _require_tools(ship=ship)
    results = update_all(
        _LAYOUT,
        updates,
        on_start=_print_start,
        on_end=_print_result,
    )
    if any(result.error is not None for result in results):
        warn("Run it again for those that failed. The others are done.")
        raise typer.Exit(1)
    if ship:
        _ship(results)


def _require_tools(*, ship: bool) -> None:
    """Stop before the first recording when something is missing."""
    if shutil.which("gh") is None:
        warn("gh is not installed. It uploads the videos.")
        raise typer.Exit(1)
    obstacle = shipping.find_obstacle(ROOT) if ship else None
    if obstacle is not None:
        warn(output.format_obstacle(obstacle))
        raise typer.Exit(1)


def _ship(results: list[UpdateResult]) -> None:
    try:
        shipping.commit(ROOT, _LAYOUT, [result.update.config for result in results])
        shipping.ship(ROOT)
    except subprocess.CalledProcessError as error:
        # Its own message is on the terminal already.
        raise typer.Exit(1) from error


def _print_start(update: Update) -> None:
    say(f"Recording {update.config}, which takes as long as its video...")


def _print_result(result: UpdateResult) -> None:
    config = result.update.config
    if result.error is None:
        say(marked(Mark.OK, f"{config}: {result.video}"))
    else:
        warn(marked(Mark.FAILED, f"{config}: {output.format_error(result.error)}"))
