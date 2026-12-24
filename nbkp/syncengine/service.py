"""What a service said when preflight asked whether a sync can use it."""

from dataclasses import dataclass
from enum import StrEnum


class ServiceState(StrEnum):
    """Whether a sync can use the service it talks to."""

    READY = "ready"
    NO_ANSWER = "no-answer"
    """Nobody answered, as when offline: expected, like an absent drive."""


@dataclass(frozen=True)
class ServiceAnswer:
    """The state of a service."""

    state: ServiceState = ServiceState.READY

    @classmethod
    def reachable(cls, *, answers: bool) -> ServiceAnswer:
        """Return the answer of a check that can only tell whether somebody answers."""
        return cls(ServiceState.READY if answers else ServiceState.NO_ANSWER)


SERVICE_READY = ServiceAnswer()
"""What a sync that talks to no service gets."""
