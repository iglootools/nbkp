"""Runs the tests that need a volume where nbkp runs, on the storage host."""

from collections.abc import Callable

import pytest

from tests._runtimes import StorageHosts, selected_runtime
from tests._runtimes.capabilities import LOCAL_VOLUME_TESTS
from tests._runtimes.not_run import LACKING, read_not_run
from tests._runtimes.scope import scope_arguments


@pytest.mark.slow
def test_the_tests_of_local_volumes_pass(
    storage_hosts: StorageHosts,
    pytestconfig: pytest.Config,
    record_property: Callable[[str, object], None],
) -> None:
    """Fails too when pytest finds no test to run there."""
    result = storage_hosts.run_pytest_beside_volumes(
        LOCAL_VOLUME_TESTS,
        "-rs",
        "--beside-volumes",
        f"--test-runtime={selected_runtime(pytestconfig)}",
        *scope_arguments(pytestconfig),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    # Nobody sees that output otherwise, nor which tests it could not run.
    for capability in read_not_run(result.stdout).elements():
        record_property(LACKING, capability.value)
