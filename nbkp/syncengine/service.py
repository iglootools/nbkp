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


class RefusalKind(StrEnum):
    """Why a service refused, when nbkp can tell, to suggest the right fix."""

    OTHER = auto()
    """Only what the service said tells."""
    REMOTE_MISSING = auto()
    """rclone's configuration has no remote of that name."""
    GATEWAY_FOLDER_MISSING = auto()
    """The gateway has no folder at the address of the remote, such as a renamed one."""
    GATEWAY_FOLDER_NOT_SERVED = auto()
    """The gateway runs, but does not give access to that folder."""


@dataclass(frozen=True)
class ServiceAnswer:
    """The state of a service, and for a refusal what it said and why."""

    state: ServiceState = ServiceState.READY
    detail: str = ""
    refusal: RefusalKind = RefusalKind.OTHER

    @classmethod
    def reachable(cls, *, answers: bool) -> ServiceAnswer:
        """Return the answer of a check that can only tell whether somebody answers."""
        return cls(ServiceState.READY if answers else ServiceState.NO_ANSWER)


SERVICE_READY = ServiceAnswer()
"""What a sync that talks to no service gets."""
