"""
Which ways an engine goes: what it can copy from, and what to.

Each model of a sync declares its own, and nothing else knows them. So a new engine, or
a new way for one, needs no other change for the config to accept or refuse a sync.
"""

from dataclasses import dataclass
from enum import StrEnum, auto


class Unserviced(StrEnum):
    """What an end of a sync can be, other than a service."""

    SYNC_ENDPOINT = auto()
    NOTHING = auto()
    """The sync goes without that end, such as one that has a list of URLs."""


type EndKind = Unserviced | str
"""What an end of a sync is: one of ``Unserviced``, or the ``type`` of its service."""


@dataclass(frozen=True)
class Route:
    """One way an engine goes: from any of ``sources`` to any of ``destinations``."""

    sources: tuple[EndKind, ...]
    destinations: tuple[EndKind, ...]

    def connects(self, source: EndKind, destination: EndKind) -> bool:
        """Return whether it goes from *source* to *destination*."""
        return source in self.sources and destination in self.destinations


BETWEEN_SYNC_ENDPOINTS = Route(
    (Unserviced.SYNC_ENDPOINT,),
    (Unserviced.SYNC_ENDPOINT,),
)
