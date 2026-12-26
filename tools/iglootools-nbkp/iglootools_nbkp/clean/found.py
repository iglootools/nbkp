"""What was found on the computer, and whether it is to delete."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum, auto

_IN_PROGRESS = timedelta(hours=1)
"""Longer than a test run: what is older belongs to none in progress."""


class FoundKind(StrEnum):
    """What something found is, in the order in which it is deleted."""

    CONTAINER = auto()
    NETWORK = auto()
    # Before the images: detaching one takes a container of ours.
    LOOP_DEVICE = auto()
    IMAGE = auto()
    TEST_MACHINE = auto()
    TEST_MACHINE_STATE = auto()
    COLIMA_MACHINE = auto()
    DOWNLOAD = auto()
    TEMPORARY_DIRECTORY = auto()


class KeepReason(StrEnum):
    """Why something of nbkp's is left alone."""

    RUNNING = auto()
    IN_USE = auto()
    """Something that is running uses it."""
    RECENT = auto()
    """It may belong to a test run in progress."""
    SHARED = auto()
    """Another project's machines may use it."""


@dataclass(frozen=True)
class Found:
    """
    Something nbkp's development left, and why it is kept, None when it is to delete.

    *name* is what its tool or the filesystem calls it. *size* is in bytes, None when
    it takes no space worth telling.
    """

    kind: FoundKind
    name: str
    size: int | None = None
    keep: KeepReason | None = None


@dataclass(frozen=True)
class Unchecked:
    """A tool that could not say what it has, because of *error*."""

    tool: str
    error: Exception


@dataclass(frozen=True)
class Inventory:
    """What was found, and the tools that could not be checked."""

    found: tuple[Found, ...]
    unchecked: tuple[Unchecked, ...] = ()

    @property
    def to_delete(self) -> tuple[Found, ...]:
        """Return what is not kept, in the order in which to delete it."""
        order = list(FoundKind)
        return tuple(
            sorted(
                (each for each in self.found if each.keep is None),
                key=lambda each: order.index(each.kind),
            ),
        )

    @property
    def kept(self) -> tuple[Found, ...]:
        """Return what is left alone."""
        return tuple(each for each in self.found if each.keep is not None)


def is_recent(created: datetime, now: datetime) -> bool:
    """Tell whether what was *created* then may belong to a test run in progress."""
    return now - created < _IN_PROGRESS
