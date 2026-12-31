"""Which disks a disk image has, for the tests on macOS."""

import subprocess
from pathlib import Path

from nbkp.mountengine.macos_images import find_attached_image


def devices_of(image: Path) -> tuple[str, ...]:
    """
    Return the disk of *image*, then its partitions and what they hold.

    Whatever else is attached to this Mac. Empty when *image* is not attached.
    """
    wanted = image.resolve()
    found = find_attached_image(
        lambda attached: Path(attached.path).resolve() == wanted,
        _run,
    )
    return found.devices if found is not None else ()


def _run(
    cmd: list[str],
    *,
    stdin: str | None = None,
    timeout_s: int = 30,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout_s,
    )
