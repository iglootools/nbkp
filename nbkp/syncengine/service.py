"""What a service said when preflight asked whether a sync can use it."""

from dataclasses import dataclass
from enum import StrEnum, auto


class ServiceState(StrEnum):
    """Whether a sync can use the service it talks to."""

    READY = auto()
    NO_ANSWER = auto()
    """Nobody answered, as when offline: expected, like an absent drive."""
    REFUSED = auto()
    """It answered, and said no. Waiting will not change that."""
    EXTRA_MISSING = auto()
    """nbkp lacks the optional package it talks to the service with."""


@dataclass(frozen=True)
class ServiceAnswer:
    """The state of a service, and for a refusal what it said."""

    state: ServiceState = ServiceState.READY
    detail: str = ""

    @classmethod
    def reachable(cls, *, answers: bool) -> ServiceAnswer:
        """Return the answer of a check that can only tell whether somebody answers."""
        return cls(ServiceState.READY if answers else ServiceState.NO_ANSWER)


SERVICE_READY = ServiceAnswer()
"""What a sync that talks to no service gets."""
