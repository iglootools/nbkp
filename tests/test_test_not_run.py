"""Tests for the summary of the tests that a runtime could not run."""

from collections import Counter

from tests._runtimes import Capability, RuntimeKind
from tests._runtimes.not_run import (
    LACKING,
    count_lacking,
    format_not_run,
    read_not_run,
)

_COUNTS = Counter({Capability.REMOTE_ZFS: 7, Capability.LOCAL_ZFS: 1})


def test_it_says_what_was_lacking_and_which_runtime_has_it() -> None:
    assert format_not_run(_COUNTS, RuntimeKind.DOCKER_SYSTEMD) == [
        "docker-systemd did not run every test:",
        "  7 tests need ZFS on the storage host",
        "  1 test needs ZFS where nbkp runs",
        "To run them: --test-runtime machine",
    ]


def test_it_says_nothing_when_every_test_ran() -> None:
    assert format_not_run(Counter(), RuntimeKind.MACHINE) == []


def test_the_counts_are_read_back_from_the_output() -> None:
    printed = "\n".join(format_not_run(_COUNTS, RuntimeKind.DOCKER_SYSTEMD))
    assert read_not_run(f"3 passed\n{printed}\n") == _COUNTS


def test_only_the_properties_about_capabilities_count() -> None:
    properties = [
        (LACKING, Capability.LOCAL_ZFS.value),
        ("other", "ZFS where nbkp runs"),
        (LACKING, Capability.LOCAL_ZFS.value),
    ]
    assert count_lacking(properties) == {Capability.LOCAL_ZFS: 2}
