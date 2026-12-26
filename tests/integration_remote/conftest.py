"""What makes this suite finish sooner: testing.md, "Parallel test execution"."""

from itertools import chain

import pytest

from tests._runtimes import selected_runtime
from tests._runtimes.selected import runtime_of


@pytest.hookimpl(tryfirst=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    """Set what `-n auto` means here."""
    return runtime_of(selected_runtime(config)).worker_count()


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
