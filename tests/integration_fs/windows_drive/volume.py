"""The Windows drive that a WSL2 distribution sees under /mnt."""

import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

_WRITABLE_BY_ALL = Path("/mnt/c/Users/Public")


@contextmanager
def open_windows_directory() -> Generator[Path]:
    """Create a directory on the drive, which fails when there is none."""
    with tempfile.TemporaryDirectory(dir=_WRITABLE_BY_ALL) as directory:
        yield Path(directory)
