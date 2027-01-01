"""The wording of the graphs of the tutorials, for the CLI to print."""

import subprocess
from pathlib import Path

from iglootools_nbkp.tutorialgraphs.check import Problem, ProblemKind
from iglootools_nbkp.tutorialgraphs.media import NoAttachmentError
from iglootools_nbkp.tutorialgraphs.shipping import Obstacle
from iglootools_nbkp.tutorialgraphs.update import Update, UpdateError

UPDATE_COMMAND = "uv run --no-sync iglootools-nbkp tutorial-graphs update"


def format_problem(problem: Problem, root: Path) -> str:
    """Return what is wrong and where, with what fixes it by hand."""
    config = problem.config
    match problem.kind:
        case ProblemKind.NO_GRAPH:
            what = "shows no backup graph. Link to the config it goes through"
        case ProblemKind.NO_SECTION:
            what = (
                f"goes through {config} without its graph. Add these two lines where"
                " it belongs:"
                f"\n    <!-- BEGIN BACKUP GRAPH: {config} -->"
                f"\n    <!-- END BACKUP GRAPH: {config} -->"
            )
        case ProblemKind.UNKNOWN_CONFIG:
            what = f"shows the graph of {config}, which is not in docs/config-examples"
        case ProblemKind.NOT_MADE:
            what = f"the graph of {config} is not made yet"
        case ProblemKind.OUTDATED:
            what = f"{config} changed since its graph was made"
        case ProblemKind.UNUSED_PICTURE:
            what = "no tutorial shows this picture. Delete it"
        case ProblemKind.NOT_INDEXED:
            what = "is not in docs/tutorials/README.md"
        case ProblemKind.NO_TUTORIAL:
            what = "no tutorial shows the graph of this config. Write one"
    return f"{problem.path.relative_to(root)}: {what}"


def format_update(update: Update, root: Path) -> str:
    """Return the config and the tutorials that show it."""
    tutorials = ", ".join(str(path.relative_to(root)) for path in update.tutorials)
    return f"{update.config}, in {tutorials}"


def format_error(error: UpdateError) -> str:
    """Return why a graph could not be made."""
    match error:
        case NoAttachmentError():
            return f"GitHub attached no video to {error.url}"
        case subprocess.CalledProcessError():
            return str(error.stderr).strip() or str(error)
        case _:
            return str(error)


def format_obstacle(obstacle: Obstacle) -> str:
    """Return why ``--ship`` cannot go on, and what to do instead."""
    match obstacle:
        case Obstacle.OTHER_BRANCH:
            return (
                "--ship only works on main. On another branch, run it without --ship,"
                " and commit the graphs with your change"
            )
        case Obstacle.UNCOMMITTED_CHANGES:
            return "--ship would also commit your changes: commit or discard them first"
