"""
The issues ``preflight troubleshoot`` explains, and the facts their fixes need.

Plain data and a pure helper: :mod:`.troubleshoot` collects and gathers them,
probing hosts where a fact takes live work, and :mod:`.output` renders them
without importing that probing.
"""

import enum
from collections.abc import Mapping
from dataclasses import dataclass, field

from nbkp.config import CredentialId, SyncConfig, SyncEndpointSlug, VolumeSlug
from nbkp.disks import LeftOver
from nbkp.policy import Severity
from nbkp.preflight.severity import PreflightErrorKind, PreflightWarningKind
from nbkp.preflight.status.endpoint import DestinationEndpointStatus
from nbkp.preflight.status.ssh import SshEndpointStatus
from nbkp.preflight.status.volume import VolumeStatus
from nbkp.syncengine.service import RefusalKind
from nbkp.syncengine.versions import OutdatedProgram


class Layer(enum.StrEnum):
    """Where an issue originates; the value is the JSON ``layer`` field."""

    SSH_ENDPOINT = enum.auto()
    VOLUME = enum.auto()
    SOURCE_ENDPOINT = enum.auto()
    DESTINATION_ENDPOINT = enum.auto()
    SYNC = enum.auto()


@dataclass(frozen=True)
class TroubleshootIssue:
    """One error (or warning) to explain, with what formatting its fix needs."""

    layer: Layer
    subject: str
    """Slug of the SSH endpoint / volume / sync endpoint / sync."""
    error: PreflightErrorKind | PreflightWarningKind
    severity: Severity
    ssh_status: SshEndpointStatus | None = None
    dst_status: DestinationEndpointStatus | None = None
    """The destination endpoint the issue is about, whose diagnostics its fix
    names."""
    vol_status: VolumeStatus | None = None
    sync: SyncConfig | None = None
    """A sync using the endpoint (endpoint layers) or the sync itself."""
    missing_programs: tuple[str, ...] = ()
    """The programs a sync needs that its host lacks."""
    outdated_programs: tuple[OutdatedProgram, ...] = ()
    """The programs it needs that its host has in too old a version."""
    missing_credentials: tuple[CredentialId, ...] = ()
    """The ids of the credentials it needs that could not be retrieved."""
    service_refusal: str = ""
    """What the service it talks to said when it refused."""
    refusal_kind: RefusalKind = RefusalKind.OTHER
    """Why it refused, when nbkp can tell."""


@dataclass(frozen=True)
class NearestDirectory:
    """The nearest directory that exists on the path of a file that was not found."""

    path: str
    mountpoint: str | None = None
    """Where the filesystem that has it is mounted, ``None`` when that is unknown."""

    @property
    def is_on_system_disk(self) -> bool:
        """Return whether no drive is mounted there, on Linux or macOS."""
        return self.mountpoint in {"/", "/System/Volumes/Data"}


@dataclass(frozen=True)
class RemediationFacts:
    """Facts the fixes show that had to be probed or generated first."""

    cleartext_devices: Mapping[VolumeSlug, str] = field(
        default_factory=dict[VolumeSlug, str],
    )
    """The cleartext device udisks actually created for each volume (e.g.
    ``/dev/mapper/<label>``).  A volume is absent when its container is locked
    or discovery failed; the fix then shows udisks's default name with a
    caveat."""
    nearest_directories: Mapping[VolumeSlug, NearestDirectory] = field(
        default_factory=dict[VolumeSlug, NearestDirectory],
    )
    """That of each disk image that was not found. A volume is absent when its host
    could not tell."""
    left_over_images: Mapping[VolumeSlug, LeftOver] = field(
        default_factory=dict[VolumeSlug, LeftOver],
    )
    """What a drive that was pulled out left of each disk image that was not found, on
    Linux. A volume is absent when there is nothing, or when its host could not
    tell."""
    newest_snapshots: Mapping[SyncEndpointSlug, str | None] = field(
        default_factory=dict[SyncEndpointSlug, str | None],
    )
    """Sync endpoint slug → name of its newest snapshot, ``None`` when it has
    none.  An endpoint is absent when its snapshots could not be listed; the
    fix then names a placeholder for the user to fill in."""
