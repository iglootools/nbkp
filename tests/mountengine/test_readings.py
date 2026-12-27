"""Reading a state until it shows a change."""

import pytest

from nbkp.mountengine.readings import read_until


def _read(states: str, *, in_a_row: int = 1) -> tuple[str, int]:
    """Read *states*, one letter each, until "x". Return the last, and how many."""
    left = iter(states)
    slept: list[float] = []
    last = read_until(
        lambda: next(left),
        lambda state: state == "x",
        attempts=4,
        delay_s=0.5,
        sleep=slept.append,
        in_a_row=in_a_row,
    )
    return last, len(slept) + 1


@pytest.mark.parametrize(
    ("states", "in_a_row", "expected"),
    [
        ("x", 1, ("x", 1)),
        ("--x", 1, ("x", 3)),
        ("----", 1, ("-", 4)),
        ("xxx", 3, ("x", 3)),
        # Gone from two readings, and back: it was only left out.
        ("xx-xxx", 3, ("x", 6)),
        ("xx--", 3, ("-", 4)),
        # The attempts run out, but not in the middle of a row.
        ("---xxx", 3, ("x", 6)),
        ("---x-", 3, ("-", 5)),
    ],
)
def test_it_reads_until_the_state_is_proven(
    states: str,
    in_a_row: int,
    expected: tuple[str, int],
) -> None:
    assert _read(states, in_a_row=in_a_row) == expected


def test_what_reading_raises_is_raised_at_once() -> None:
    with pytest.raises(StopIteration):
        _read("--")
