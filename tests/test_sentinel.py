"""Tests for what sentinels hold."""

from uuid import UUID

import pytest

from nbkp.sentinel import (
    Sentinel,
    UnknownSentinelError,
    parse_sentinel,
    render_sentinel,
)

_ID = UUID(int=1, version=4)


def test_a_sentinel_is_read_back() -> None:
    content = Sentinel(id=_ID)

    text = render_sentinel(content)

    assert text.isascii()
    assert parse_sentinel(text) == content


@pytest.mark.parametrize(
    "text",
    [
        f"version: 4\nid: {_ID}",
        "version: 3",
        "?",
        "a: [",
    ],
)
def test_anything_else_is_not_understood(text: str) -> None:
    with pytest.raises(UnknownSentinelError):
        parse_sentinel(text)


@pytest.mark.parametrize(
    "text",
    ["", "\n", "version: 1\nsync: photos\n", "version: 2\nsyncs: [photos]\n"],
)
def test_an_older_sentinel_has_no_id(text: str) -> None:
    assert parse_sentinel(text) is None
