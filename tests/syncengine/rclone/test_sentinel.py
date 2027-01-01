"""Tests for the sentinel of a folder on a cloud storage service."""

import pytest

from nbkp.config import SyncSlug
from nbkp.syncengine.rclone.sentinel import parse_sentinel
from tests.rclone_config import sentinel_of


@pytest.mark.parametrize("sync", ["photos-to-cloud", "2024", "null", "1e3", "x" * 50])
def test_a_sentinel_names_its_syncs(sync: str) -> None:
    assert parse_sentinel(sentinel_of(sync)) == (SyncSlug(sync),)
    assert {*(parse_sentinel(sentinel_of(sync, "a")) or ())} == {"a", sync}


def test_what_a_later_sentinel_adds_is_left_alone() -> None:
    assert parse_sentinel(f"{sentinel_of('photos')}note: kept\n") == ("photos",)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "photos",
        "syncs: [photos]",
        "version: 2",
        "version: 2\nsyncs: []",
        "version: 2\nsyncs: photos",
        "version: 1\nsync: photos",
        "version: 3\nsyncs: [photos]",
        "version: 2\nsyncs: [Not a slug]",
        "version: 2\nsyncs: ['photos",
        "\x00",
    ],
)
def test_anything_else_names_no_sync(text: str) -> None:
    assert parse_sentinel(text) is None
