"""A pool for the ZFS tests."""

import getpass
from collections.abc import Generator
from pathlib import Path

import pytest

from tests._zfs_helpers import ZfsDestination, ZfsPool, open_destination
from tests.integration_fs.zfs.volume import open_local_pool


@pytest.fixture
def zfs_pool(tmp_path: Path) -> Generator[ZfsPool]:
    """Create a pool."""
    with open_local_pool(tmp_path) as pool:
        yield pool


@pytest.fixture
def zfs_destination(zfs_pool: ZfsPool) -> Generator[ZfsDestination]:
    """Create a destination for the user of the tests."""
    with open_destination(zfs_pool, "photos", user=getpass.getuser()) as destination:
        yield destination
