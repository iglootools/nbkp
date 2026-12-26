"""The wording of what the computer has, for the CLI to print."""

import shlex
import subprocess
from collections.abc import Sequence

from iglootools.api import format_size

from iglootools_nbkp.clean.found import Found, FoundKind, KeepReason

_NOUNS = {
    FoundKind.CONTAINER: "container",
    FoundKind.NETWORK: "Docker network",
    FoundKind.LOOP_DEVICE: "loop device",
    FoundKind.IMAGE: "image",
    FoundKind.TEST_MACHINE: "test machine",
    FoundKind.TEST_MACHINE_STATE: "key of a test machine",
    FoundKind.COLIMA_MACHINE: "Colima machine, with its images",
    FoundKind.DOWNLOAD: "download",
    FoundKind.TEMPORARY_DIRECTORY: "temporary directory",
}
_STOP_COMMANDS = {
    FoundKind.CONTAINER: "docker rm --force --volumes",
    FoundKind.TEST_MACHINE: "limactl stop",
    FoundKind.COLIMA_MACHINE: "colima stop",
}


def describe(found: Found) -> str:
    """Return what *found* is and its name, short for an image that has none."""
    name = found.name.removeprefix("sha256:")
    is_id = name != found.name
    return f"{_NOUNS[found.kind]} {f'{name[:12]} (untagged)' if is_id else name}"


def format_to_delete(to_delete: Sequence[Found]) -> list[str]:
    """Return a line per item, its size first."""
    return [
        f"{'' if found.size is None else format_size(found.size):>8}  {describe(found)}"
        for found in to_delete
    ]


def format_kept(found: Found) -> str:
    """Return why *found* is left alone, and how to stop it when it runs."""
    match found.keep:
        case KeepReason.RUNNING:
            command = f"{_STOP_COMMANDS[found.kind]} {shlex.quote(found.name)}"
            why = f"it is running. If nothing uses it: '{command}'"
        case KeepReason.IN_USE:
            why = "something that is running uses it"
        case KeepReason.RECENT:
            why = "it is less than an hour old, so a test run may be using it"
        case KeepReason.SHARED:
            why = "machines that are not nbkp's may use it"
        case None:
            raise ValueError(found)
    return f"left {describe(found)}: {why}"


def format_error(error: Exception) -> str:
    """Return what the tool said when it could not delete something."""
    if isinstance(error, subprocess.CalledProcessError):
        return str(error.stderr).strip() or str(error)
    else:
        return str(error)


def total_size(found: Sequence[Found]) -> int:
    """Return the bytes *found* takes, those that images share counted for each."""
    return sum(each.size or 0 for each in found)
