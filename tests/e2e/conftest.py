"""How many workers this suite runs with."""

import pytest

from tests._runtimes import SuiteDemand, selected_runtime
from tests._runtimes.selected import runtime_of

# One per test, since each starts several containers. Raise it when adding a test.
_DEMAND = SuiteDemand(tests=4, extras=False)


@pytest.hookimpl(tryfirst=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    """Set what `-n auto` means here."""
    return runtime_of(selected_runtime(config)).worker_count(_DEMAND)


def pytest_configure(config: pytest.Config) -> None:
    """Have pytest-xdist hand out tests one by one, not several long ones in a row."""
    config.option.maxschedchunk = 1  # noqa: DC05 -- read by pytest-xdist
