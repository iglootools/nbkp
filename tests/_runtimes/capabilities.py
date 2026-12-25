"""
Which tests run on which test runtime.

A test declares what it needs, with ``@pytest.mark.needs(Capability.ZFS)``, and a
runtime what it provides, in :data:`PROVIDES`. A test runs where all it needs is
provided. See docs/test-runtimes.md, whose matrix is generated from here.
"""

from collections.abc import Iterable, Mapping
from enum import StrEnum

import pytest

from tests._runtimes import RuntimeKind


class Capability(StrEnum):
    """What a test can need of the runtime. The value completes "it needs ..."."""

    STORAGE_HOST = "a storage host and a bastion, over SSH"
    LOCAL_BTRFS = "a btrfs volume where nbkp runs"
    LOCAL_ZFS = "ZFS where nbkp runs"
    DEMO_CONTAINER = "the container of `nbkp demo seed --docker`"


PROVIDES: Mapping[RuntimeKind, frozenset[Capability]] = {
    RuntimeKind.DOCKER_SYSTEMD: frozenset(
        {Capability.STORAGE_HOST, Capability.LOCAL_BTRFS},
    ),
    RuntimeKind.DOCKER_NOSYSTEMD: frozenset(
        {
            Capability.STORAGE_HOST,
            Capability.LOCAL_BTRFS,
            Capability.DEMO_CONTAINER,
        },
    ),
    RuntimeKind.MACHINE: frozenset(
        {
            Capability.STORAGE_HOST,
            Capability.LOCAL_BTRFS,
            Capability.LOCAL_ZFS,
        },
    ),
}
"""
What each runtime provides, in the order of the matrix.

A promise: a test that needs it then runs, and fails when it is not there after all, so
that a runtime cannot lose something and its tests skip without a word.
"""


def needs_of(item: pytest.Item) -> frozenset[Capability]:
    """Return what a test needs: its marks, and a storage host if it uses one."""
    marked = {need for mark in item.iter_markers("needs") for need in mark.args}
    uses_host = "storage_hosts" in getattr(item, "fixturenames", ())
    return frozenset(marked | ({Capability.STORAGE_HOST} if uses_host else set()))


def missing(needs: frozenset[Capability], runtime: RuntimeKind) -> list[Capability]:
    """Return what *runtime* lacks of *needs*, in the order they are declared."""
    return [need for need in Capability if need in needs - PROVIDES[runtime]]


def runs_nowhere(needs: frozenset[Capability]) -> bool:
    """Tell whether no runtime provides all of *needs*."""
    return all(missing(needs, runtime) for runtime in RuntimeKind)


def skip_what_is_not_provided(
    items: Iterable[pytest.Item],
    runtime: RuntimeKind,
) -> None:
    """
    Skip the tests that need more than *runtime* provides.

    Raises when a test needs what no runtime provides together: it would never run.
    """
    for item in items:
        needs = needs_of(item)
        if runs_nowhere(needs):
            wanted = "; ".join(sorted(needs))
            message = f"{item.nodeid} runs on no test runtime. It needs: {wanted}"
            raise pytest.UsageError(message)
        if lacking := missing(needs, runtime):
            reason = f"{runtime} does not provide: {'; '.join(lacking)}"
            item.add_marker(pytest.mark.skip(reason=reason))
