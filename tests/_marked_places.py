"""What a fake host says of its places: each has an id of its own."""

import re
import shlex
import subprocess
from pathlib import PurePosixPath
from uuid import NAMESPACE_URL, UUID, uuid5

from nbkp.fsprotocol import VOLUME_SENTINEL
from nbkp.identity.script import locate_script
from nbkp.sentinel import Sentinel, render_sentinel

_STEP = re.compile(r"^step=(\d+)\n(.*)$", re.MULTILINE)


def marked_id(path: str, *, is_volume: bool = False) -> UUID:
    """Return the id of what is at *path* of a fake host: a volume, or a folder."""
    return uuid5(NAMESPACE_URL, f"volume:{path}" if is_volume else path)


def answer(cmd: list[str]) -> subprocess.CompletedProcess[str] | None:
    """Return what *cmd* says when it looks at places, ``None`` for any other one."""
    match cmd:
        case ["sh", "-c", script, "sh", path] if script == locate_script():
            system = "/dev/system /"
            lines = [path, f"/dev/drive {path}", system, system, "yes"]
        case ["sh", "-c", script] if steps := _STEP.findall(script):
            [root] = re.findall(r"^cd -- (.*) \|\| exit", script, re.MULTILINE)
            [path] = shlex.split(root)
            lines = [line for n, command in steps for line in _said(path, n, command)]
        case _:
            return None
    return subprocess.CompletedProcess(cmd, 0, "\n".join(lines), "")


def _said(root: str, number: str, command: str) -> list[str]:
    function, *args = shlex.split(command)
    if not function.endswith("marker"):
        return [f"{number} there"]
    marker = PurePosixPath(root, args[-1])
    is_volume = marker.name == VOLUME_SENTINEL
    place_id = marked_id(str(marker.parent), is_volume=is_volume)
    text = render_sentinel(Sentinel(id=place_id))
    contents = [f"{number} content {line}" for line in text.splitlines()]
    return [*contents, f"{number} there"]
