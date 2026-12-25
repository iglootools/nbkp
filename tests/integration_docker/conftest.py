from collections.abc import Generator

import pytest

_MAX_WORKERS = 8


@pytest.hookimpl(wrapper=True)
def pytest_xdist_auto_num_workers() -> Generator[None, int, int]:
    """Cap `-n auto`: past 8, starting more containers costs more than they save."""
    return min((yield), _MAX_WORKERS)
