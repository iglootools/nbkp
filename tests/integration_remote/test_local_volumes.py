"""Runs the tests that need a volume where nbkp runs, on the storage host."""

import pytest

from tests._runtimes import StorageHosts, selected_runtime
from tests._runtimes.capabilities import LOCAL_VOLUME_TESTS


@pytest.mark.slow
def test_the_tests_of_local_volumes_pass(
    storage_hosts: StorageHosts,
    pytestconfig: pytest.Config,
) -> None:
    """Fails too when pytest finds no test to run there."""
    result = storage_hosts.run_pytest_beside_volumes(
        LOCAL_VOLUME_TESTS,
        "-rs",
        "--beside-volumes",
        f"--test-runtime={selected_runtime(pytestconfig)}",
    )
    assert result.returncode == 0, result.stdout + result.stderr
