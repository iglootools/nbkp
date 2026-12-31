"""
Fails a run whose tests took longer than they may, for CI to notice when they slow down.

The budgets are those of the workflows: docs/guidelines/testing.md, "Keep each CI job
within its time budget".
"""

import time
from collections.abc import Iterable
from typing import Any

import pytest

from tests._runtimes.shared.docker_images import BUILD_SECONDS

_SHOWN = 10
_BUILDING = "image_build_seconds"
_STARTED = pytest.StashKey[float]()
_BUILT = pytest.StashKey[float]()


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add `--time-budget`, which CI gives through `PYTEST_ADDOPTS`."""
    parser.addoption(
        "--time-budget",
        type=int,
        metavar="SECONDS",
        help="fail when the tests take longer than this, and list the slowest",
    )


def pytest_sessionstart(session: pytest.Session) -> None:
    """Note when the tests start."""
    session.config.stash[_STARTED] = time.monotonic()
    session.config.stash[_BUILT] = 0.0


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node: Any) -> None:  # noqa: ANN401 -- xdist has no types for it
    """Note how long a worker of pytest-xdist built images, while the others waited."""
    stash = node.config.stash
    seconds = getattr(node, "workeroutput", {}).get(_BUILDING, 0.0)
    stash[_BUILT] = max(stash[_BUILT], seconds)


def pytest_sessionfinish(session: pytest.Session) -> None:
    """Fail a run that passed, but over its budget."""
    output = getattr(session.config, "workeroutput", None)
    if output is not None:
        output[_BUILDING] = sum(BUILD_SECONDS)
    if (
        is_over_budget(_elapsed(session.config), _budget(session.config))
        and session.exitstatus == pytest.ExitCode.OK
    ):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter,
    config: pytest.Config,
) -> None:
    """Say that the run is over its budget, and which tests to look at."""
    budget, elapsed = _budget(config), _elapsed(config)
    if budget is None or not is_over_budget(elapsed, budget):
        return
    reports = [
        report
        for outcome in ("passed", "failed")
        for report in terminalreporter.getreports(outcome)
    ]
    seconds = [(report.nodeid, report.duration) for report in reports]
    for line in format_over_budget(elapsed, budget, seconds):
        terminalreporter.write_line(line, red=True)


def is_over_budget(elapsed: float, budget: int | None) -> bool:
    """Tell whether *elapsed* seconds are more than the budget, if there is one."""
    return budget is not None and elapsed > budget


def format_over_budget(
    elapsed: float,
    budget: int,
    seconds: Iterable[tuple[str, float]],
) -> list[str]:
    """Return what to print, given how long each test took, slowest first."""
    slowest = sorted(seconds, key=lambda test: test[1], reverse=True)[:_SHOWN]
    return [
        f"The tests took {elapsed:.0f} s, over their budget of {budget} s.",
        'See docs/guidelines/testing.md, "Keep each CI job within its time budget".',
        "The slowest:",
        *(f"  {duration:.1f} s {nodeid}" for nodeid, duration in slowest),
    ]


def _budget(config: pytest.Config) -> int | None:
    # Only the run as a whole counts, not each worker of pytest-xdist.
    if hasattr(config, "workerinput"):
        return None
    budget = config.getoption("--time-budget")
    assert budget is None or isinstance(budget, int)
    return budget


def _elapsed(config: pytest.Config) -> float:
    # An image is only built when its files change. CI then has none in its cache, and
    # does not keep the one of a job that fails.
    built = max(config.stash[_BUILT], sum(BUILD_SECONDS))
    return time.monotonic() - config.stash[_STARTED] - built
