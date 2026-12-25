"""Runs the tests of tests/integration_local/, on the storage host."""

import pytest

from tests._runtimes import StorageHosts


@pytest.mark.slow
def test_the_tests_of_local_volumes_pass(storage_hosts: StorageHosts) -> None:
    """They skip there what the runtime does not provide, by the same rule as here."""
    result = storage_hosts.run_pytest_on_host("tests/integration_local", "-rs")
    assert result.returncode == 0, result.stdout + result.stderr
