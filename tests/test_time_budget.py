"""Tests for the time budget of a run."""

from tests._time_budget import format_over_budget, is_over_budget


def test_a_run_is_over_its_budget_only_when_it_took_longer() -> None:
    assert is_over_budget(60.1, 60)
    assert not is_over_budget(60, 60)


def test_a_run_without_a_budget_is_never_over_it() -> None:
    assert not is_over_budget(10_000, None)


def test_the_slowest_tests_are_named_first() -> None:
    seconds = [(f"test_{n}", float(n)) for n in range(12)]

    said, _, _, *slowest = format_over_budget(90.4, 60, seconds)

    assert "took 90 s, over their budget of 60 s" in said
    assert slowest[0] == "  11.0 s test_11"
    assert len(slowest) == 10
