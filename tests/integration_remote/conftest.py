"""
What makes this suite finish sooner, its ZFS volume and the drive it pulls out.

The former: testing.md, "Parallel test execution".
"""

from collections.abc import Generator
from itertools import chain

import pytest

from nbkp.config import RemoteVolume, SshEndpoint
from tests._runtimes import SuiteDemand, selected_runtime
from tests._runtimes.selected import runtime_of
from tests._storage_fixtures import ssh_run
from tests._storage_fixtures.pulled_drive import drive_to_pull_out
from tests._zfs_helpers import ZfsDestination, ZfsPool, open_destination, open_pool

_ZFS_POOL = "nbkp-remote"


@pytest.hookimpl(tryfirst=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    """Set what `-n auto` means here."""
    return runtime_of(selected_runtime(config)).worker_count(SuiteDemand())


def pytest_configure(config: pytest.Config) -> None:
    """Have pytest-xdist hand out tests one by one, not several long ones in a row."""
    config.option.maxschedchunk = 1  # noqa: DC05 -- read by pytest-xdist


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """
    Start the tests marked `slow` first, so that no worker ends on one.

    Each is followed by a quick one, since a worker's first batch is two tests.
    """
    slow = [item for item in items if item.get_closest_marker("slow") is not None]
    quick = [item for item in items if item.get_closest_marker("slow") is None]
    pairs = chain.from_iterable(zip(slow, quick, strict=False))
    items[:] = [*pairs, *slow[len(quick) :], *quick[len(slow) :]]


@pytest.fixture(scope="session")
def image_prefix(storage_endpoint: SshEndpoint) -> str:
    """
    Return how the path of a disk image on the storage host has to start.

    A container knows its own disks by its hostname, and ignores any other: testing.md,
    "Parallel test execution".
    """
    hostname = ssh_run(storage_endpoint, ["hostname"]).stdout.strip()
    return f"/home/{storage_endpoint.user}/{hostname}-"


@pytest.fixture
def pulled_drive(storage_endpoint: SshEndpoint) -> Generator[RemoteVolume]:
    """Return the volume of a drive that a test can pull out."""
    with drive_to_pull_out(storage_endpoint) as volume:
        yield volume


@pytest.fixture(scope="session")
def zfs_pool(storage_endpoint: SshEndpoint) -> Generator[ZfsPool]:
    """Create a pool on the storage host."""

    def run(command: list[str]) -> None:
        ssh_run(storage_endpoint, command)

    # A run that was killed left its pool behind: a VM is kept between runs.
    ssh_run(
        storage_endpoint,
        ["sudo", "-n", "zpool", "destroy", "-f", _ZFS_POOL],
        check=False,
    )
    image = f"/home/{storage_endpoint.user}/{_ZFS_POOL}.img"
    with open_pool(run, _ZFS_POOL, image=image, root="/srv/zfs-backups") as pool:
        yield pool


@pytest.fixture
def zfs_destination(
    zfs_pool: ZfsPool,
    storage_endpoint: SshEndpoint,
) -> Generator[ZfsDestination]:
    """Create a destination for the user nbkp logs in as."""
    user = storage_endpoint.user
    assert user is not None
    with open_destination(zfs_pool, "photos", user=user) as destination:
        yield destination


@pytest.fixture
def remote_zfs_volume(
    zfs_destination: ZfsDestination,
    storage_endpoint: SshEndpoint,
) -> RemoteVolume:
    """RemoteVolume pointing at a ZFS destination."""
    return RemoteVolume(
        slug="zfs",
        ssh_endpoint=storage_endpoint.slug,
        path=zfs_destination.path,
    )
