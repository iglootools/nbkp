"""The combined result of every preflight phase."""

from dataclasses import dataclass

from nbkp.config import SshEndpointSlug, SyncEndpointSlug, SyncSlug, VolumeSlug
from nbkp.preflight.status.endpoint import (
    DestinationEndpointStatus,
    SourceEndpointStatus,
)
from nbkp.preflight.status.ssh import SshEndpointStatus
from nbkp.preflight.status.sync import SyncStatus
from nbkp.preflight.status.volume import VolumeStatus


@dataclass(frozen=True)
class PreflightResult:
    """Complete result of the preflight check cascade."""

    ssh_endpoint_statuses: dict[SshEndpointSlug, SshEndpointStatus]
    volume_statuses: dict[VolumeSlug, VolumeStatus]
    source_endpoint_statuses: dict[SyncEndpointSlug, SourceEndpointStatus]
    destination_endpoint_statuses: dict[SyncEndpointSlug, DestinationEndpointStatus]
    sync_statuses: dict[SyncSlug, SyncStatus]
