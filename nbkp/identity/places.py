"""Which place was found, next to the one that the lock has under its name."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum, auto
from uuid import UUID

from nbkp.sentinel import UnknownSentinelError, parse_sentinel


class PlaceStatus(StrEnum):
    """What the sentinels of a place say, next to the id that its name has."""

    LOCKED = auto()
    """It is the one that the lock has."""
    WITHOUT_ID = auto()
    """Neither it nor its name has an id."""
    NOT_LOCKED = auto()
    """It has an id, and its name has none in the lock."""
    LOST_ID = auto()
    """Its name has an id, and what is there has none: it may be another drive."""
    ANOTHER = auto()
    """It is not the one that the lock has."""
    OF_ANOTHER_NAME = auto()
    """The config has another name for it."""
    TWO_IDS = auto()
    """Its two sentinels do not agree."""
    NOT_UNDERSTOOD = auto()
    """Its sentinel says something else than an id."""
    UNREADABLE = auto()


@dataclass(frozen=True)
class FoundPlace[Id = UUID]:
    """What a place says of itself."""

    status: PlaceStatus
    found_id: Id | None = None
    other_name: str | None = None
    """The one that has this id already, for ``OF_ANOTHER_NAME``."""

    @property
    def is_conflict(self) -> bool:
        """Return whether nothing may use the place before a person handled it."""
        return self.status not in {PlaceStatus.LOCKED, PlaceStatus.NOT_LOCKED}


def identify(
    texts: Sequence[str],
    locked_id: UUID | None,
    others: Collection[tuple[str, UUID]],
) -> FoundPlace:
    """
    Return which place has sentinels with these *texts*.

    *locked_id* is the id that the lock has for its name, and *others* are the names and
    the ids of the places that it cannot be.
    """
    try:
        said = [parse_sentinel(text) for text in texts]
    except UnknownSentinelError:
        return FoundPlace(PlaceStatus.NOT_UNDERSTOOD)
    match list({content.id: None for content in said if content is not None}):
        case []:
            lost = locked_id is not None
            return FoundPlace(PlaceStatus.LOST_ID if lost else PlaceStatus.WITHOUT_ID)
        case [found]:
            other = next((name for name, place_id in others if place_id == found), None)
            return FoundPlace(_status(locked_id, found, other), found, other)
        case _:
            return FoundPlace(PlaceStatus.TWO_IDS)


def compare_id[Id](found: Id, locked: Id | None) -> FoundPlace[Id]:
    """Return which place has the id *found*, when its name has *locked* in the lock."""
    return FoundPlace(_status(locked, found, None), found)


def _status[Id](locked: Id | None, found: Id, other: str | None) -> PlaceStatus:
    if locked == found:
        return PlaceStatus.LOCKED
    elif other is not None:
        return PlaceStatus.OF_ANOTHER_NAME
    else:
        return PlaceStatus.ANOTHER if locked is not None else PlaceStatus.NOT_LOCKED
