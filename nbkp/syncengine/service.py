"""What a service said when preflight asked whether a sync can use it."""

import re
from dataclasses import dataclass
from enum import StrEnum, auto

NO_ANSWER = re.compile(
    r"dial tcp|no such host|i/o timeout|connection re(fused|set)|no route to host"
    r"|network is unreachable|TLS handshake timeout|deadline exceeded"
    r"|timeout awaiting response headers"
    r"|Client\.Timeout|Bad Gateway|Service Unavailable|Gateway Timeout",
)
"""How rclone and restic, or the Go library under them, word that nobody answered."""


class ServiceState(StrEnum):
    """Whether a sync can use the service it talks to."""

    READY = auto()
    NO_ANSWER = auto()
    """Nobody answered, as when offline: expected, like an absent drive."""
    REFUSED = auto()
    """It answered, and said no. Waiting will not change that."""
    EXTRA_MISSING = auto()
    """nbkp lacks the optional package it talks to the service with."""
    FOLDER_NOT_MARKED = auto()
    """It answered, but the sentinel of the folder does not give it to this sync."""
    REPOSITORY_NOT_CONFIRMED = auto()
    """It opened, but the config does not give the id of that repository."""
    FILE_REFUSED = auto()
    """Nobody was asked: the sync cannot use a configuration file it needs."""
    LOCAL_FOLDER = auto()
    """Nobody was asked: it is a folder of the host that runs the sync, the detail."""


class RefusalKind(StrEnum):
    """Why a sync cannot use its service, when nbkp can tell, to suggest the fix."""

    OTHER = auto()
    """Only what the service said tells."""
    REMOTE_MISSING = auto()
    """rclone's configuration has no remote of that name."""
    REMOTE_FOLDER_MISSING = auto()
    """The folder that the remote itself stands for does not exist, or no longer."""
    SENTINEL_MISSING = auto()
    """The folder has no sentinel, or does not exist."""
    SENTINEL_OF_ANOTHER_SYNC = auto()
    """The sentinel names other syncs only, which are the detail of the answer."""
    SENTINEL_SHARED_UNSAFELY = auto()
    """It also names the sync in the detail, which may not write to the same folder."""
    SENTINEL_UNREADABLE = auto()
    """nbkp does not understand what the sentinel says."""
    GATEWAY_CUT_OFF = auto()
    """The gateway answers, and the storage behind it does not answer the gateway."""
    FILE_MISSING = auto()
    """The configuration file is not on this machine."""
    FILE_UNREADABLE = auto()
    """It is there, and cannot be read, or is to be sent and not text."""
    FILE_NOT_ENCRYPTED = auto()
    """It would be sent with its secrets in clear."""
    FILE_RENEWS_SIGN_IN = auto()
    """Its tool saves renewed sign-ins in it, which would be lost with the copy."""
    REPOSITORY_MISSING = auto()
    """There is no restic repository at that address, or no longer."""
    REPOSITORY_ID_NOT_WRITTEN = auto()
    """The config has no id to compare with that of the repository, the detail."""
    ANOTHER_REPOSITORY = auto()
    """The config has another id than that of the repository, the detail."""
    WRONG_PASSWORD = auto()
    """The password does not open the restic repository."""


@dataclass(frozen=True)
class ServiceAnswer:
    """The state of a service, what it said when it refused, and why if known."""

    state: ServiceState = ServiceState.READY
    detail: str = ""
    refusal: RefusalKind = RefusalKind.OTHER

    @classmethod
    def reachable(cls, *, answers: bool) -> ServiceAnswer:
        """Return the answer of a check that can only tell whether somebody answers."""
        return cls(ServiceState.READY if answers else ServiceState.NO_ANSWER)


SERVICE_READY = ServiceAnswer()
"""What a sync that talks to no service gets."""
