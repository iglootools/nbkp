"""
Which tests are left to the weekly run, for a pull request not to wait for them.

Which ones, and when to run them on a pull request too: docs/guidelines/testing.md,
"What runs when".
"""

import pytest

from tests._runtimes import Capability, RuntimeKind
from tests._runtimes.capabilities import (
    LOCAL_VOLUME_RUNNER,
    LOCAL_VOLUMES,
    PROVIDES,
    missing,
    needs_of,
)


def add_scope_options(parser: pytest.Parser) -> None:
    """Add `--weekly` and `--not-on`, which CI gives through `PYTEST_ADDOPTS`."""
    parser.addoption(
        "--weekly",
        action="store_true",
        help="run the tests marked weekly too",
    )
    # Plain strings, as for --test-runtime.
    parser.addoption(
        "--not-on",
        choices=[kind.value for kind in RuntimeKind],
        help="leave out the tests that this runtime can run",
    )


def scope_arguments(config: pytest.Config) -> list[str]:
    """Return the options that give another pytest the scope of this one."""
    not_on = config.getoption("--not-on")
    return [
        *(["--weekly"] if config.getoption("--weekly") else []),
        *([f"--not-on={not_on}"] if not_on is not None else []),
    ]


def left_to_weekly(
    items: list[pytest.Item],
    config: pytest.Config,
) -> list[pytest.Item]:
    """Return the tests marked weekly, unless they were asked for."""
    if config.getoption("--weekly"):
        return []
    return [item for item in items if item.get_closest_marker("weekly") is not None]


def left_to_other_runtime(
    items: list[pytest.Item],
    config: pytest.Config,
    runtime: RuntimeKind,
) -> list[pytest.Item]:
    """Return the tests that the runtime of `--not-on` can run, if it was given."""
    not_on = config.getoption("--not-on")
    if not_on is None:
        return []
    other = RuntimeKind(not_on)
    return [
        item
        for item in items
        if covers(
            other,
            runtime,
            needs_of(item),
            runs_others=item.nodeid.startswith(LOCAL_VOLUME_RUNNER),
        )
    ]


def covers(
    other: RuntimeKind,
    runtime: RuntimeKind,
    needs: frozenset[Capability],
    *,
    runs_others: bool = False,
) -> bool:
    """
    Tell whether *other* tests all that a test with *needs* does on *runtime*.

    A test that *runs_others*, those of the local volumes, tests more where there are
    more kinds of volumes, whatever it needs itself.
    """
    more_volumes = PROVIDES[runtime] & LOCAL_VOLUMES - PROVIDES[other]
    return not missing(needs, other) and not (runs_others and more_volumes)
