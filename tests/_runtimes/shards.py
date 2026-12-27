"""Splits a suite between CI jobs: `--shard 2/3` runs the second third of it."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

import pytest


class InvalidShardError(ValueError):
    """`--shard` is not of the form 1/3."""

    def __init__(self, text: str) -> None:
        super().__init__(
            f"--shard takes a number of a total, such as 1/3, not {text!r}",
        )
        self.text = text


@dataclass(frozen=True)
class Shard:
    """One of the *count* parts of a suite, numbered from 1."""

    number: int
    count: int


def add_shard_option(parser: pytest.Parser) -> None:
    """Add `--shard`, which CI gives through `PYTEST_ADDOPTS`."""
    parser.addoption(
        "--shard",
        metavar="NUMBER/COUNT",
        help="run one part of the tests, for CI to split them between jobs",
    )


def parse_shard(text: str) -> Shard:
    """Return the shard that *text* names; raises InvalidShardError."""
    match = re.fullmatch(r"(\d+)/(\d+)", text)
    if match is None or not 1 <= int(match[1]) <= int(match[2]):
        raise InvalidShardError(text)
    return Shard(int(match[1]), int(match[2]))


def tests_in_shard[T](slow: Sequence[T], quick: Sequence[T], shard: Shard) -> list[T]:
    """
    Return the tests of *shard*: every test is in exactly one.

    The slow ones are dealt out apart from the others, for each shard to get its share.
    """
    first = shard.number - 1
    return [*slow[first :: shard.count], *quick[first :: shard.count]]
