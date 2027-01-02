"""
What a sync copies from or to: an endpoint, on a volume or on a service.

One on a volume has a name in the config. One on a service has what tells it from the
others there: a path, or nothing when the service is one place as a whole.
"""

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import override

from nbkp.config.protocol.slugs import ServiceSlug, SyncEndpointSlug


@dataclass(frozen=True, order=True)
class CloudFolder:
    """A folder on a cloud service, which has no name of its own in the config."""

    service: ServiceSlug
    path: str

    @override
    def __str__(self) -> str:
        """Return how messages call it, which no slug can be mistaken for."""
        return f"{self.service}:{self.path}"

    def overlaps(self, other: CloudFolder) -> bool:
        """Return whether one holds the other, for two folders of one service."""
        mine, its = PurePosixPath(self.path), PurePosixPath(other.path)
        # On a service such as SFTP, a path without a slash starts at the home folder.
        return mine.is_absolute() == its.is_absolute() and (
            mine.is_relative_to(its) or its.is_relative_to(mine)
        )


@dataclass(frozen=True, order=True)
class Repository:
    """An encrypted repository, which has the name of its service."""

    service: ServiceSlug

    @override
    def __str__(self) -> str:
        """Return how messages call it."""
        return self.service


@dataclass(frozen=True, order=True)
class ServiceSource:
    """All that a service has, known by its address, such as a database server."""

    service: ServiceSlug

    @override
    def __str__(self) -> str:
        """Return how messages call it."""
        return self.service


@dataclass(frozen=True, order=True)
class GitServer:
    """A git server that a sync has the URLs of, and that has no name in the config."""

    host: str

    @override
    def __str__(self) -> str:
        """Return how messages call it."""
        return f"the git server {self.host}"


@dataclass(frozen=True)
class Commands:
    """
    Whatever the commands of the user fetch, as one source.

    nbkp cannot tell what that is. It can tell that it is none of the others.
    """

    @override
    def __str__(self) -> str:
        """Return how messages call it."""
        return "what a command fetches"


type PlaceSlug = SyncEndpointSlug | CloudFolder | ServiceSource | GitServer | Commands
"""What has an id that nbkp made, and a sync can copy from or to."""

type EndSlug = PlaceSlug | Repository
"""What a sync can copy from, or to."""

type OnService = CloudFolder | Repository | ServiceSource
"""What a sync can use on a service that the config names."""
