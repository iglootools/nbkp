"""A pool of the tests' own, in a file, and a destination on it."""

import getpass
import os
import subprocess
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path

import pytest

_POOL_SIZE = 256 * 1024 * 1024


@dataclass(frozen=True)
class ZfsDestination:
    """A directory on the pool, and the dataset mounted at its ``staging/``."""

    path: Path
    dataset: str


def sudo(*args: str) -> None:
    """Run *args* as root, which creating pools and datasets takes."""
    subprocess.run(["sudo", "-n", *args], check=True)


@pytest.fixture(scope="session")
def zfs_pool(tmp_path_factory: pytest.TempPathFactory) -> Generator[Path]:
    """Create a pool for the session, and return the directory it is mounted at."""
    base = tmp_path_factory.mktemp("zfs")
    image = base / "pool.img"
    image.touch()
    os.truncate(image, _POOL_SIZE)
    root = base / _pool_name()
    sudo("zpool", "create", "-m", str(root), _pool_name(), str(image))
    yield root
    sudo("zpool", "destroy", "-f", _pool_name())


def _pool_name() -> str:
    return f"nbkp-test-{os.getpid()}"


@pytest.fixture
def zfs_destination(
    zfs_pool: Path,
    request: pytest.FixtureRequest,
) -> Generator[ZfsDestination]:
    """Create a destination set up as docs/usage.md says, for the user of the tests."""
    user = getpass.getuser()
    parent = f"{_pool_name()}/t{abs(hash(request.node.name))}"
    dataset = f"{parent}/staging"
    path = zfs_pool / parent.rpartition("/")[2]
    sudo("zfs", "create", parent)
    sudo("zfs", "create", dataset)
    sudo("chown", user, str(path), str(path / "staging"))
    sudo("zfs", "allow", user, "snapshot,destroy,mount", dataset)
    yield ZfsDestination(path=path, dataset=dataset)
    sudo("zfs", "destroy", "-r", parent)
