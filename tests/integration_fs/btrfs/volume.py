"""The btrfs volume of the storage host, where the tests of local volumes run."""

import os
import shutil
import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import pytest

BTRFS_MOUNT = Path(os.environ.get("NBKP_BTRFS_MOUNT", "/srv/btrfs-backups"))


@contextmanager
def open_btrfs_directory() -> Generator[Path]:
    """Create a directory on the volume, and delete it with the subvolumes in it."""
    if not BTRFS_MOUNT.is_dir():
        pytest.fail(
            f"no btrfs volume at {BTRFS_MOUNT}. Run these tests on a storage host, with"
            " `uv run pytest tests/integration_remote/test_local_volumes.py`",
        )
    directory = BTRFS_MOUNT / f"test-{os.getpid()}"
    directory.mkdir()
    try:
        yield directory
    finally:
        for snapshot in directory.glob("snapshots/*"):
            _btrfs("property", "set", str(snapshot), "ro", "false")
            _btrfs("subvolume", "delete", str(snapshot))
        _btrfs("subvolume", "delete", str(directory / "staging"))
        shutil.rmtree(directory)


def _btrfs(*args: str) -> None:
    """Run btrfs, which fails on what is no subvolume."""
    subprocess.run(["btrfs", *args], capture_output=True, check=False)
