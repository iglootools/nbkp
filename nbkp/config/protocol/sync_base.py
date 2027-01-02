"""What every sync has in common, whichever engine moves its data."""

from typing import Annotated, Literal

from pydantic import Field

from nbkp.config.protocol.base import ConfigModel
from nbkp.config.protocol.credentials import CredentialId
from nbkp.config.protocol.slugs import SLUG_RULE, SyncEndSlug, SyncSlug

type SyncEnd = Literal["source", "destination"]
"""One of the two ends of a sync, as its field is called."""


class BaseSyncConfig(ConfigModel):
    """
    What every sync has, whichever engine moves its data.

    A sync goes from its source to its destination. Each is the slug of a sync endpoint,
    or of a service where ``service_ends`` allows one. ``Config`` tells which it is, as
    only it has the sections they are in. An engine that reads or writes something else,
    such as a list of URLs, goes without that end.
    """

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
    def service_ends(self) -> tuple[SyncEnd, ...]:
        """Return the ends that may be a service, rather than a sync endpoint."""
        return ()

    @property
    def ends(self) -> tuple[SyncEndSlug, ...]:
        """Return the slugs of the ends this sync has, source first."""
        return tuple(s for s in (self.source, self.destination) if s is not None)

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

    @property
    def service_types(self) -> tuple[str, ...]:
        """Return the types its service may have."""
        return ()

    @property
    def needs_service(self) -> bool:
        """Return whether an end of ``service_ends`` must be a service."""
        return True
