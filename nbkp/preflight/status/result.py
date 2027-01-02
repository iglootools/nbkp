"""The combined result of every preflight phase."""

from dataclasses import dataclass, replace
from typing import Self

from nbkp.config import (
    Config,
    SshEndpointSlug,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)
from nbkp.identity.findings import IdentityFindings, RecordingKind
from nbkp.preflight.status.endpoint import (
    DestinationEndpointStatus,
    SourceEndpointStatus,
)
from nbkp.preflight.status.ssh import SshEndpointStatus
from nbkp.preflight.status.sync import SyncErrorKind, SyncStatus
from nbkp.preflight.status.volume import VolumeStatus


@dataclass(frozen=True)
class PreflightResult:
    """Complete result of the preflight check cascade."""

    ssh_endpoint_statuses: dict[SshEndpointSlug, SshEndpointStatus]
    volume_statuses: dict[VolumeSlug, VolumeStatus]
    source_endpoint_statuses: dict[SyncEndpointSlug, SourceEndpointStatus]
    destination_endpoint_statuses: dict[SyncEndpointSlug, DestinationEndpointStatus]
    sync_statuses: dict[SyncSlug, SyncStatus]
    identity: IdentityFindings | None = None
    """Which places the syncs use, ``None`` when that was not looked at."""

    def with_recorded(self, findings: IdentityFindings, config: Config) -> Self:
        """
        Return this once *findings* were to be recorded.

        When that failed, the syncs of *config* that need it cannot run: the next time,
        nothing would tell another drive from the one of today.
        """
        unrecorded = (
            findings.syncs_to_record(config)
            if findings.recording.kind is RecordingKind.FAILED
            else frozenset[SyncSlug]()
        )
        return replace(
            self,
            identity=findings,
            sync_statuses={
                slug: _not_recorded(status) if slug in unrecorded else status
                for slug, status in self.sync_statuses.items()
            },
        )


def _not_recorded(status: SyncStatus) -> SyncStatus:
    if SyncErrorKind.DISABLED in status.errors:
        return status
    errors = [*status.errors, SyncErrorKind.LOCK_NOT_WRITTEN]
    return status.model_copy(update={"errors": errors})
