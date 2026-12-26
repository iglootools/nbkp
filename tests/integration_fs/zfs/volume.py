"""A ZFS pool on the system the tests run on."""

import os
import subprocess
from contextlib import AbstractContextManager
from pathlib import Path

from tests._zfs_helpers import ZfsPool, open_pool


def open_local_pool(directory: Path) -> AbstractContextManager[ZfsPool]:
    """Create a pool in *directory*, and destroy it at the end."""

    def run(command: list[str]) -> None:
        subprocess.run(command, check=True)

    name = f"nbkp-test-{os.getpid()}"
    return open_pool(
        run,
        name,
        image=str(directory / "pool.img"),
        root=str(directory / name),
    )
