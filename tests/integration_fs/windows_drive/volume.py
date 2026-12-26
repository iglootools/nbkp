"""The Windows drive that a WSL2 distribution sees under /mnt."""

import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from tests._runtimes.wsl2 import WITHOUT_PERMISSIONS

_WRITABLE_BY_ALL = "Users/Public"


@contextmanager
def open_windows_directory(*, permissions: bool) -> Generator[Path]:
    """
    Create a directory on the drive, which fails when there is none.

    Without *permissions*, the drive is mounted as WSL does by default.
    """
    drive = Path("/mnt/c") if permissions else WITHOUT_PERMISSIONS
    with tempfile.TemporaryDirectory(dir=drive / _WRITABLE_BY_ALL) as directory:
        yield Path(directory)
