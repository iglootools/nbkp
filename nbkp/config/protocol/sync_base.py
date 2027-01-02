"""What every sync has in common, whichever engine moves its data."""

from typing import Annotated, ClassVar

from pydantic import Field

from nbkp.config.protocol.base import ConfigModel
from nbkp.config.protocol.credentials import CredentialId
from nbkp.config.protocol.ends import EndSlug, OnService, Server
from nbkp.config.protocol.routes import Route
from nbkp.config.protocol.slugs import (
    SLUG_RULE,
    ServiceSlug,
    SyncEndSlug,
    SyncSlug,
)


class BaseSyncConfig(ConfigModel):
    """
    What every sync has, whichever engine moves its data.

    A sync goes from its source to its destination. Each is the slug of a sync endpoint,
    or of a service where ``routes`` has one. ``Config`` tells which it is, as
    only it has the sections they are in. An engine that reads or writes something else,
    such as a list of URLs, goes without that end.
    """

    routes: ClassVar[tuple[Route, ...]]
    """The ways the engine goes, and so which services it reads and writes."""

    slug: Annotated[SyncSlug, SLUG_RULE]
    source: SyncEndSlug | None = Field(
        default=None,
        min_length=1,
        description="Source sync endpoint slug",
    )
    destination: SyncEndSlug | None = Field(
        default=None,
        min_length=1,
        description="Destination sync endpoint slug",
    )
    enabled: bool = Field(default=True, description="Whether this sync is active")

    @property
    def ends(self) -> tuple[SyncEndSlug, ...]:
        """Return the slugs of the ends this sync has, source first."""
        return tuple(s for s in (self.source, self.destination) if s is not None)

    @property
    def unnamed_sources(self) -> tuple[EndSlug, ...]:
        """Return what the engine copies from when it has no ``source``."""
        return ()

    @property
    def edits_in_place(self) -> bool:
        """Return whether it can change a file that is there, rather than replace it."""
        return False

    def end_on(self, service: ServiceSlug) -> OnService:
        """Return what the engine uses on *service*: all of it, unless it says more."""
        return Server(service)

    @property
    def credential_ids(self) -> tuple[CredentialId, ...]:
        """Return the ids of the credentials the engine needs, each once."""
        return ()

    @property
    def keeps_history(self) -> bool:
        """Return whether what the engine writes has the older versions in it."""
        return False

    @property
    def reads_in_place_snapshots(self) -> bool:
        """Return whether the engine can read a snapshot in the place of the source."""
        return True


class HostSyncConfig(BaseSyncConfig):
    """
    What the syncs whose engine is not rsync have in common.

    The engine runs on one host, the one that holds the endpoints, and may need
    credentials for something outside the volumes.
    """

    allow_remote: bool = Field(
        default=False,
        description=(
            "Allow the sync's credentials and configuration files to be sent to a"
            " remote host, when that is where its volumes are. Without it, such a sync"
            " is refused"
        ),
    )


class ServiceSyncConfig(HostSyncConfig):
    """What the syncs that can read or write a service have in common."""
