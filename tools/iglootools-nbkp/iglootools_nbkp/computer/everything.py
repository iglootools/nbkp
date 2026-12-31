"""Finding everything nbkp's development left on the computer, and deleting it."""

import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from iglootools_nbkp.computer.directories import (
    delete_directory,
    find_temporary_directories,
)
from iglootools_nbkp.computer.dockerleftovers import (
    DockerException,
    delete_from_docker,
    find_docker_leftovers,
)
from iglootools_nbkp.computer.found import (
    Found,
    FoundKind,
    Inventory,
    KeepReason,
    Unchecked,
)
from iglootools_nbkp.computer.machines import (
    MachineDirs,
    classify_colima_machines,
    classify_test_machines,
    delete_colima_machine,
    delete_test_machine,
    list_machines,
)
from nbkp.remote.testkit.constants import STORAGE_CONTAINER_NAME

_TOOL_ERRORS = (DockerException, subprocess.SubprocessError, OSError)


@dataclass(frozen=True)
class Computer:
    """Where to look: the project's checkouts, and the directories of this computer."""

    checkouts: tuple[Path, ...]
    machine_dirs: MachineDirs
    temp_dir: Path


def take_inventory(
    computer: Computer,
    now: datetime,
    *,
    unlabeled: bool = False,
) -> Inventory:
    """
    List what is there. A tool that cannot be asked is named, not an error.

    With *unlabeled*, includes what builds left in Docker for any project.
    """
    dirs = computer.machine_dirs
    in_docker = _ask(
        "Docker",
        lambda: find_docker_leftovers(now, unlabeled=unlabeled),
    )
    in_lima = _ask(
        "Lima",
        lambda: classify_test_machines(
            list_machines("limactl"),
            dirs,
            computer.checkouts,
        ),
    )
    in_colima = _ask(
        "Colima",
        lambda: classify_colima_machines(list_machines("colima"), dirs),
    )
    answers = (in_docker, in_lima, in_colima)
    in_temp_dir = find_temporary_directories(
        computer.temp_dir,
        now,
        is_demo_running=_may_demo_be_running(in_docker),
    )
    return Inventory(
        found=(
            *(
                each
                for answer in answers
                if isinstance(answer, list)
                for each in answer
            ),
            *in_temp_dir,
        ),
        unchecked=tuple(each for each in answers if isinstance(each, Unchecked)),
    )


def _ask(tool: str, find: Callable[[], list[Found]]) -> list[Found] | Unchecked:
    try:
        return find()
    except _TOOL_ERRORS as error:
        return Unchecked(tool, error)


def _may_demo_be_running(in_docker: list[Found] | Unchecked) -> bool:
    return isinstance(in_docker, Unchecked) or any(
        found.name == STORAGE_CONTAINER_NAME and found.keep is KeepReason.RUNNING
        for found in in_docker
    )


@dataclass(frozen=True)
class Deletion:
    """How deleting something ended: *error* is None when it is gone."""

    found: Found
    error: Exception | None = None


def delete_all(
    to_delete: Sequence[Found],
    *,
    on_end: Callable[[Deletion], None],
    delete: Callable[[Found], None] | None = None,
) -> list[Deletion]:
    """Delete each of *to_delete*, in order, going on after one that fails."""

    def attempt(found: Found) -> Deletion:
        deletion = _attempt(found, delete or _delete)
        on_end(deletion)
        return deletion

    return [attempt(found) for found in to_delete]


def _attempt(found: Found, delete: Callable[[Found], None]) -> Deletion:
    try:
        delete(found)
    except _TOOL_ERRORS as error:
        return Deletion(found, error)
    return Deletion(found)


def _delete(found: Found) -> None:
    match found.kind:
        case (
            FoundKind.CONTAINER
            | FoundKind.NETWORK
            | FoundKind.LOOP_DEVICE
            | FoundKind.IMAGE
        ):
            delete_from_docker(found)
        case FoundKind.TEST_MACHINE:
            delete_test_machine(found.name)
        case FoundKind.COLIMA_MACHINE:
            delete_colima_machine(found.name)
        case (
            FoundKind.TEST_MACHINE_STATE
            | FoundKind.DOWNLOAD
            | FoundKind.TEMPORARY_DIRECTORY
        ):
            delete_directory(found.name)
