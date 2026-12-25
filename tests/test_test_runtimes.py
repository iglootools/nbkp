"""Tests for what decides which tests run where (docs/test-runtimes.md)."""

from pathlib import Path

import pytest
import yaml

from tests._runtimes import RuntimeKind, selected_runtime
from tests._runtimes.capabilities import (
    PROVIDES,
    Capability,
    missing,
    runs_nowhere,
)

_WORKFLOW = Path(__file__).parents[1] / ".github" / "workflows" / "preflight.yml"


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({}, RuntimeKind.DOCKER_SYSTEMD),
        # What the jobs of preflight.yml without a runtime set.
        ({"NBKP_TEST_RUNTIME": ""}, RuntimeKind.DOCKER_SYSTEMD),
        ({"NBKP_TEST_RUNTIME": "machine"}, RuntimeKind.MACHINE),
    ],
)
def test_selected_runtime(environ: dict[str, str], expected: RuntimeKind) -> None:
    assert selected_runtime(environ) is expected


def test_an_unknown_runtime_is_refused_with_the_known_ones() -> None:
    with pytest.raises(pytest.UsageError, match="'docker', not one of: docker-systemd"):
        selected_runtime({"NBKP_TEST_RUNTIME": "docker"})


def test_a_test_lacks_what_the_runtime_does_not_provide() -> None:
    needs = frozenset({Capability.STORAGE_HOST, Capability.LOCAL_ZFS})

    assert missing(needs, RuntimeKind.MACHINE) == []
    assert missing(needs, RuntimeKind.DOCKER_SYSTEMD) == [Capability.LOCAL_ZFS]


def test_needs_that_no_runtime_provides_together_run_nowhere() -> None:
    btrfs, zfs = Capability.LOCAL_BTRFS, Capability.LOCAL_ZFS
    provides = {
        RuntimeKind.DOCKER_SYSTEMD: frozenset({btrfs}),
        RuntimeKind.MACHINE: frozenset({zfs}),
    }

    assert runs_nowhere(frozenset({btrfs, zfs}), provides)
    assert not runs_nowhere(frozenset({zfs}), provides)
    assert not runs_nowhere(frozenset(), provides)


def test_every_runtime_says_what_it_provides_and_runs_in_ci() -> None:
    jobs = yaml.safe_load(_WORKFLOW.read_text())["jobs"]

    assert set(PROVIDES) == set(RuntimeKind)
    assert set(jobs["test"]["strategy"]["matrix"]["runtime"]) == set(RuntimeKind)
