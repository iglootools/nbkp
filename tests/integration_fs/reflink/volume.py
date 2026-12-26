"""The XFS volume of the storage host, where the tests of local volumes run."""

import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

XFS_MOUNT = Path("/srv/xfs-backups")


@contextmanager
def open_xfs_directory() -> Generator[Path]:
    """Create a directory on the volume, which fails when there is none."""
    with tempfile.TemporaryDirectory(dir=XFS_MOUNT) as directory:
        yield Path(directory)
