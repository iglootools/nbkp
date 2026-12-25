"""How many workers this suite runs with."""

import pytest

from tests._runtimes.workers import worker_count

# One per test, since each starts several containers. Raise it when adding a test.
_TESTS = 3


@pytest.hookimpl(tryfirst=True)
def pytest_xdist_auto_num_workers() -> int:
    """Set what `-n auto` means here."""
    return worker_count(containers=_TESTS)


def pytest_configure(config: pytest.Config) -> None:
    """Have pytest-xdist hand out tests one by one, not several long ones in a row."""
    config.option.maxschedchunk = 1  # noqa: DC05 -- read by pytest-xdist
