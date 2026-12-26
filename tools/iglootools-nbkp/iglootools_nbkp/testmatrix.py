"""
The matrix of tests and test runtimes in docs/test-runtimes.md.

It collects the tests, and applies to each the rule that decides where it runs, so the
matrix shows what the suites do.
"""

import contextlib
import io
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest
from iglootools.api import Suite

from tests._runtimes import Capability, RuntimeKind
from tests._runtimes.capabilities import missing, needs_of

type Needs = frozenset[Capability]


class CollectionError(RuntimeError):
    """The tests could not be collected."""


@dataclass(frozen=True)
class CollectedTest:
    """A test, by the file it is in, relative to the project."""

    file: str
    needs: Needs


class _Collector:
    """Keeps the tests pytest finds."""

    def __init__(self) -> None:
        self.items: list[pytest.Item] = []

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        """Keep the tests, once the plugins are done with them."""
        self.items = session.items


def collect_tests(root: Path) -> list[CollectedTest]:
    """Collect the tests of the project in *root*, running none."""
    collector = _Collector()
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        status = pytest.main(
            [
                *("--collect-only", "-q", "-p", "no:cacheprovider"),
                *("--rootdir", str(root), str(root / "tests")),
            ],
            plugins=[collector],
        )
    if status != pytest.ExitCode.OK:
        raise CollectionError(output.getvalue()[-2000:])
    return [
        CollectedTest(item.path.relative_to(root).as_posix(), needs_of(item))
        for item in collector.items
    ]


def format_matrix(tests: Iterable[CollectedTest], suites: Sequence[Suite]) -> str:
    """Return the table."""
    header = ["Suite", "Tests", "What they need", *(f"`{k}`" for k in RuntimeKind)]
    by_suite = defaultdict[str, list[CollectedTest]](list)
    for test in tests:
        by_suite[_suite_of(test, suites).name].append(test)
    rows = [row for suite in suites for row in _rows(suite, by_suite[suite.name])]
    table = ["| " + " | ".join(row) + " |" for row in [header, *rows]]
    table.insert(1, "|" + "---|" * len(header))
    return "\n".join(table)


def _suite_of(test: CollectedTest, suites: Sequence[Suite]) -> Suite:
    for suite in suites:
        if test.file.startswith(suite.paths) and not test.file.startswith(suite.ignore):
            return suite
    message = f"{test.file} is in no suite of pyproject.toml"
    raise CollectionError(message)


def _rows(suite: Suite, tests: list[CollectedTest]) -> list[list[str]]:
    """Return a row for the suite, and one for its tests that need something else."""
    counts = Counter(test.needs for test in tests)
    if not counts:
        return []
    usual = counts.most_common(1)[0][0]
    return [
        _row(suite, usual, [path.rstrip("/") for path in suite.paths]),
        *(
            _row(suite, needs, sorted({t.file for t in tests if t.needs == needs}))
            for needs, _ in counts.most_common()
            # A few tests of a suite need less than the others: they run with them.
            if needs - usual
        ),
    ]


def _row(suite: Suite, needs: Needs, paths: list[str]) -> list[str]:
    wanted = "; ".join(need for need in Capability if need in needs) or "nothing"
    runs = (
        ["**runs**" if not missing(needs, kind) else "no" for kind in RuntimeKind]
        if needs
        else ["once, without a runtime", *[""] * (len(RuntimeKind) - 1)]
    )
    return [f"`{suite.name}`", ", ".join(f"`{p}`" for p in paths), wanted, *runs]
