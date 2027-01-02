"""Tests for telling which place was found from what its sentinels say."""

from uuid import UUID

import pytest

from nbkp.identity.places import FoundPlace, PlaceStatus, identify
from nbkp.sentinel import Sentinel, render_sentinel

_A, _B, _C = (UUID(int=n, version=4) for n in (1, 2, 3))


def _text(place_id: UUID) -> str:
    return render_sentinel(Sentinel(id=place_id))


@pytest.mark.parametrize(
    ("texts", "locked_id", "expected"),
    [
        ([], None, FoundPlace(PlaceStatus.WITHOUT_ID)),
        # An older sentinel, which is an empty file.
        (["", "\n"], None, FoundPlace(PlaceStatus.WITHOUT_ID)),
        ([_text(_A)], _A, FoundPlace(PlaceStatus.LOCKED, _A)),
        (["", _text(_A)], _A, FoundPlace(PlaceStatus.LOCKED, _A)),
        ([_text(_A), _text(_A)], None, FoundPlace(PlaceStatus.NOT_LOCKED, _A)),
        ([""], _A, FoundPlace(PlaceStatus.LOST_ID)),
        ([_text(_B)], _A, FoundPlace(PlaceStatus.ANOTHER, _B)),
        ([_text(_A), _text(_B)], _A, FoundPlace(PlaceStatus.TWO_IDS)),
        ([_text(_C)], _A, FoundPlace(PlaceStatus.OF_ANOTHER_NAME, _C, "other")),
        ([_text(_C)], None, FoundPlace(PlaceStatus.OF_ANOTHER_NAME, _C, "other")),
        (["id: 1"], _A, FoundPlace(PlaceStatus.NOT_UNDERSTOOD)),
        (["version: [", _text(_A)], _A, FoundPlace(PlaceStatus.NOT_UNDERSTOOD)),
    ],
)
def test_identify(
    texts: list[str],
    locked_id: UUID | None,
    expected: FoundPlace,
) -> None:
    assert identify(texts, locked_id, [("other", _C)]) == expected
