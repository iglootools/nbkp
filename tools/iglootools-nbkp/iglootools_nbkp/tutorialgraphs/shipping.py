"""Opening a pull request for the graphs, and merging it once green."""

import subprocess
from collections.abc import Callable, Sequence
from enum import StrEnum, auto
from pathlib import Path

from iglootools_nbkp.tutorialgraphs.sections import Layout

_SUBJECT = "docs(tutorials): update the backup graphs"

type RunFn = Callable[[Sequence[str], Path], str]
"""Runs a command in a directory and returns what it printed.

Raises ``subprocess.CalledProcessError`` when it fails."""


class Obstacle(StrEnum):
    """Why the checkout cannot ship."""

    OTHER_BRANCH = auto()
    UNCOMMITTED_CHANGES = auto()


def run_command(command: Sequence[str], directory: Path) -> str:
    """Run *command* in *directory*, its errors shown as they come."""
    return subprocess.run(
        command,
        cwd=directory,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout


def find_obstacle(root: Path, run: RunFn = run_command) -> Obstacle | None:
    """
    Return why the checkout at *root* cannot ship, if anything.

    To be called before recording: an upload cannot be taken back.
    """
    if run(["git", "branch", "--show-current"], root).strip() != "main":
        return Obstacle.OTHER_BRANCH
    elif run(["git", "status", "--porcelain", "--untracked-files=no"], root):
        return Obstacle.UNCOMMITTED_CHANGES
    else:
        return None


def commit(
    root: Path,
    layout: Layout,
    configs: Sequence[str],
    run: RunFn = run_command,
) -> None:
    """Commit the tutorials and the pictures, which show the graphs of *configs*."""
    listed = "\n".join(f"- {config}" for config in configs)
    run(["git", "add", "--", str(layout.tutorials), str(layout.pictures)], root)
    run(
        [
            *("git", "commit", "--quiet", "--message", _SUBJECT),
            *("--message", f"Made by `iglootools-nbkp tutorial-graphs`:\n\n{listed}"),
        ],
        root,
    )


def ship(root: Path) -> None:
    """Move the commit to a branch, open its pull request, and merge it once green."""
    subprocess.run(
        ["iglootools", "repo", "pull-requests", "ship"],
        cwd=root,
        check=True,
    )
