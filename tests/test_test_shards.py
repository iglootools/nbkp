"""Tests for how CI splits a suite between jobs."""

import pytest

from tests._runtimes.shards import (
    InvalidShardError,
    Shard,
    parse_shard,
    tests_in_shard as in_shard,
)


@pytest.mark.parametrize("count", [1, 2, 3, 20])
def test_every_test_is_in_exactly_one_shard(count: int) -> None:
    slow, quick = ["s1", "s2", "s3", "s4"], [f"q{n}" for n in range(11)]

    shards = [in_shard(slow, quick, Shard(n, count)) for n in range(1, count + 1)]

    assert sorted(test for shard in shards for test in shard) == sorted(slow + quick)


def test_each_shard_gets_its_share_of_the_slow_tests() -> None:
    shards = [in_shard(["s1", "s2", "s3"], ["q1"], Shard(n, 3)) for n in (1, 2, 3)]

    assert shards == [["s1", "q1"], ["s2"], ["s3"]]


def test_a_shard_is_a_number_of_a_total() -> None:
    assert parse_shard("2/3") == Shard(2, 3)


@pytest.mark.parametrize("text", ["", "2", "0/3", "4/3", "1/0", "a/b", "1/3 "])
def test_anything_else_is_refused(text: str) -> None:
    with pytest.raises(InvalidShardError):
        parse_shard(text)
