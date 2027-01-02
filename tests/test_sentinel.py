"""Tests for what the sentinels of volumes and sync endpoints hold."""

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
        "version: 2\nsyncs: [photos]",
        f"version: 4\nid: {_ID}",
        "version: 3",
        "?",
        "a: [",
    ],
)
def test_anything_else_is_not_understood(text: str) -> None:
    with pytest.raises(UnknownSentinelError):
        parse_sentinel(text)
