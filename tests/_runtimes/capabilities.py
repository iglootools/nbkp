"""
Which tests run where.

A test declares what it needs, with ``@pytest.mark.needs(Capability.LOCAL_BTRFS)``, and
a runtime what it provides, in its ``RUNTIME``. A test runs where all it needs is
provided. See docs/test-runtimes.md, whose matrix is generated from both.
"""

from collections.abc import Mapping

import pytest

from tests._runtimes import Capability, RuntimeKind
from tests._runtimes.selected import runtime_of

LOCAL_VOLUMES = frozenset(
    {
        Capability.LOCAL_BTRFS,
        Capability.LOCAL_XFS,
        Capability.LOCAL_ZFS,
        Capability.LOCAL_WINDOWS_DRIVE,
    },
)
"""
What a test can use only where the volumes are, on the storage host.

The pytest that a developer or CI starts skips the tests that need one of these. Its
tests/integration_remote/test_local_volumes.py starts another on the storage host, with
`--beside-volumes`, which runs them and nothing else.
"""

LOCAL_VOLUME_TESTS = "tests/integration_fs"
"""The tests that pytest on the storage host is given."""

LOCAL_VOLUME_RUNNER = "tests/integration_remote/test_local_volumes.py"
"""The test that starts it."""

PROVIDES: Mapping[RuntimeKind, frozenset[Capability]] = {
    kind: runtime_of(kind).provides for kind in RuntimeKind
}
"""What each runtime provides, in the order of the matrix."""


def add_beside_volumes_option(parser: pytest.Parser) -> None:
    """Add `--beside-volumes`, for the pytest that runs on the storage host."""
    parser.addoption(
        "--beside-volumes",
        action="store_true",
        help="run the tests that need a volume where nbkp runs, and only those",
    )


def needs_of(item: pytest.Item) -> frozenset[Capability]:
    """Return what a test needs: its marks, and a storage host if it uses one."""
    marked = {need for mark in item.iter_markers("needs") for need in mark.args}
    uses_host = "storage_hosts" in getattr(item, "fixturenames", ())
    return frozenset(marked | ({Capability.STORAGE_HOST} if uses_host else set()))


def missing(needs: frozenset[Capability], runtime: RuntimeKind) -> list[Capability]:
    """Return what *runtime* lacks of *needs*, in the order they are declared."""
    return [need for need in Capability if need in needs - PROVIDES[runtime]]


def runs_nowhere(
    needs: frozenset[Capability],
    provides: Mapping[RuntimeKind, frozenset[Capability]] = PROVIDES,
) -> bool:
    """Tell whether no runtime provides all of *needs*."""
    return not any(needs <= provided for provided in provides.values())


def why_skipped(
    needs: frozenset[Capability],
    runtime: RuntimeKind,
    *,
    beside_volumes: bool,
) -> str | None:
    """Return why a test with these *needs* does not run here, or None if it does."""
    if not beside_volumes and needs & LOCAL_VOLUMES:
        return "runs on the storage host, through test_local_volumes.py"
    if lacking := missing(needs, runtime):
        return f"{runtime} does not provide: {'; '.join(lacking)}"
    return None


def select_tests(
    items: list[pytest.Item],
    runtime: RuntimeKind,
    *,
    beside_volumes: bool,
) -> list[pytest.Item]:
    """
    Skip the tests that cannot run here, and return those to leave out.

    Beside the volumes, those are the tests that already run elsewhere. Raises when a
    test would run nowhere.
    """
    for item in items:
        needs = needs_of(item)
        if runs_nowhere(needs):
            wanted = "; ".join(sorted(needs))
            message = f"{item.nodeid} runs on no test runtime. It needs: {wanted}"
            raise pytest.UsageError(message)
        if needs & LOCAL_VOLUMES and not item.nodeid.startswith(LOCAL_VOLUME_TESTS):
            message = f"{item.nodeid} needs a local volume: {LOCAL_VOLUME_TESTS}/ only"
            raise pytest.UsageError(message)
        reason = why_skipped(needs, runtime, beside_volumes=beside_volumes)
        if reason is not None:
            item.add_marker(pytest.mark.skip(reason=reason))
    return [i for i in items if beside_volumes and not needs_of(i) & LOCAL_VOLUMES]
