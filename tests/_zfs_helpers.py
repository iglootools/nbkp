"""A pool of the tests' own, in a file, and destinations on it, on any host."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass

# ZFS keeps 128 MiB of a small pool for itself.
_POOL_SIZE = 512 * 1024 * 1024

type Run = Callable[[list[str]], object]
"""Runs a command on the host of the pool, and raises when it fails."""


@dataclass(frozen=True)
class ZfsPool:
    """A pool, mounted at *root*."""

    run: Run
    name: str
    root: str

    def sudo(self, *args: str) -> None:
        """Run *args* as root, which creating pools and datasets takes."""
        self.run(["sudo", "-n", *args])


@dataclass(frozen=True)
class ZfsDestination:
    """A directory on the pool, and the dataset mounted at its ``staging/``."""

    path: str
    dataset: str


@contextmanager
def open_pool(run: Run, name: str, *, image: str, root: str) -> Generator[ZfsPool]:
    """Create a pool in the file *image*, and destroy it at the end."""
    pool = ZfsPool(run, name, root)
    run(["truncate", "-s", str(_POOL_SIZE), image])
    # Compressed, a file of zeros would take no room, and no test could fill the pool.
    pool.sudo("zpool", "create", "-O", "compression=off", "-m", root, name, image)
    try:
        yield pool
    finally:
        pool.sudo("zpool", "destroy", "-f", name)
        run(["rm", "-f", image])


@contextmanager
def open_dataset(pool: ZfsPool, name: str, *, user: str) -> Generator[str]:
    """Create a dataset that *user* may take snapshots of, and return its path."""
    dataset, path = f"{pool.name}/{name}", f"{pool.root}/{name}"
    pool.sudo("zfs", "create", dataset)
    pool.sudo("chown", user, path)
    pool.sudo("zfs", "allow", user, "snapshot,destroy,mount", dataset)
    try:
        yield path
    finally:
        pool.sudo("zfs", "destroy", "-r", dataset)


@contextmanager
def open_destination(
    pool: ZfsPool,
    name: str,
    *,
    user: str,
) -> Generator[ZfsDestination]:
    """Create a destination set up as docs/usage.md says, for *user*."""
    parent, dataset = f"{pool.name}/{name}", f"{pool.name}/{name}/staging"
    path = f"{pool.root}/{name}"
    pool.sudo("zfs", "create", parent)
    pool.sudo("zfs", "create", dataset)
    pool.sudo("chown", user, path, f"{path}/staging")
    pool.sudo("zfs", "allow", user, "snapshot,destroy,mount", dataset)
    try:
        yield ZfsDestination(path=path, dataset=dataset)
    finally:
        pool.sudo("zfs", "destroy", "-r", parent)
