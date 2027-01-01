"""What every sync has in common, whichever engine moves its data."""

from typing import Annotated

from pydantic import Field

from nbkp.config.protocol.base import ConfigModel
from nbkp.config.protocol.credentials import CredentialId
from nbkp.config.protocol.slugs import (
    SLUG_RULE,
    ServiceSlug,
    SyncEndpointSlug,
    SyncSlug,
)


class BaseSyncConfig(ConfigModel):
    """
    What every sync has, whichever engine moves its data.

    A sync has a source, a destination or both; its engine says which.
    """

    slug: Annotated[SyncSlug, SLUG_RULE]
    source: SyncEndpointSlug | None = Field(
        default=None,
        min_length=1,
        description="Source sync endpoint slug",
    )
    destination: SyncEndpointSlug | None = Field(
        default=None,
        min_length=1,
        description="Destination sync endpoint slug",
    )
    enabled: bool = Field(default=True, description="Whether this sync is active")

    @property
    def endpoint_slugs(self) -> tuple[SyncEndpointSlug, ...]:
        """Return the slugs of the sync endpoints this sync uses, source first."""
        return tuple(s for s in (self.source, self.destination) if s is not None)

    @property
    def credential_ids(self) -> tuple[CredentialId, ...]:
        """Return the ids of the credentials the engine needs, each once."""
        return ()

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

    service: ServiceSlug | None = Field(
        default=None,
        min_length=1,
        description="Slug of the `services` entry the sync reads from or writes to",
    )

    @property
    def service_types(self) -> tuple[str, ...]:
        """Return the types its service may have."""
        return ()
