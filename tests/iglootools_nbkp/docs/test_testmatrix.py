import pytest
from iglootools.api import Suite
from iglootools_nbkp.docs.testmatrix import (
    CollectedTest,
    CollectionError,
    format_matrix,
)

from tests._runtimes import Capability

_SUITES = [
    Suite("unit", ("tests/",), ("tests/fs/",), "auto", quick=True, needs=()),
    Suite("fs", ("tests/fs/",), (), "auto", quick=False, needs=()),
]
_ZFS = frozenset({Capability.LOCAL_ZFS})


def _rows(tests: list[CollectedTest]) -> list[str]:
    return [r for r in format_matrix(tests, _SUITES).splitlines() if r[:3] == "| `"]


def test_a_suite_has_a_row_and_its_tests_that_need_more_another() -> None:
    nothing = frozenset[Capability]()
    rows = _rows(
        [
            CollectedTest("tests/test_a.py", nothing),
            CollectedTest("tests/fs/test_b.py", nothing),
            CollectedTest("tests/fs/test_b.py", nothing),
            CollectedTest("tests/fs/test_zfs.py", _ZFS),
        ],
    )

    assert rows == [
        "| `unit` | `tests` | nothing | once, without a runtime |  |  |  |",
        "| `fs` | `tests/fs` | nothing | once, without a runtime |  |  |  |",
        (
            "| `fs` | `tests/fs/test_zfs.py` | ZFS where nbkp runs"
            " | no | no | **runs** | no |"
        ),
    ]


def test_the_tests_of_a_suite_that_need_less_have_no_row() -> None:
    rows = _rows(
        [
            CollectedTest("tests/fs/test_zfs.py", _ZFS),
            CollectedTest("tests/fs/test_zfs.py", _ZFS),
            CollectedTest("tests/fs/test_b.py", frozenset()),
        ],
    )

    assert rows == [
        "| `fs` | `tests/fs` | ZFS where nbkp runs | no | no | **runs** | no |",
    ]


def test_a_test_outside_every_suite_is_an_error() -> None:
    with pytest.raises(CollectionError, match="in no suite"):
        format_matrix([CollectedTest("other/test_a.py", frozenset())], _SUITES)
