"""
The issues ``preflight troubleshoot`` explains, and the facts their fixes need.

Plain data and a pure helper: :mod:`.troubleshoot` collects and gathers them,
probing hosts where a fact takes live work, and :mod:`.output` renders them
without importing that probing.
"""

import enum
from collections.abc import Mapping
from dataclasses import dataclass, field

from nbkp.config import LocalVolume, RemoteVolume, SyncConfig
from nbkp.disks import AuthRuleBlock
from nbkp.policy import Severity
from nbkp.preflight.severity import PreflightErrorKind, PreflightWarningKind
from nbkp.preflight.status.endpoint import DestinationEndpointStatus
from nbkp.preflight.status.ssh import SshEndpointStatus
from nbkp.preflight.status.volume import VolumeStatus
from nbkp.remote.endpoints import ResolvedEndpoints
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
    """The destination endpoint a warning is about, whose diagnostics its
    fix names."""
    vol_status: VolumeStatus | None = None
    sync: SyncConfig | None = None
    """A sync using the endpoint (endpoint layers) or the sync itself."""
    missing_programs: tuple[str, ...] = ()
    """The programs a sync needs that its host lacks."""
    outdated_programs: tuple[OutdatedProgram, ...] = ()
    """The programs it needs that its host has in too old a version."""
    missing_credentials: tuple[str, ...] = ()
    """The ids of the credentials it needs that could not be retrieved."""
    service_refusal: str = ""
    """What the service it talks to said when it refused."""


@dataclass(frozen=True)
class RemediationFacts:
    """Facts the fixes show that had to be probed or generated first."""

    cleartext_devices: Mapping[str, str] = field(default_factory=dict[str, str])
    """Volume slug → cleartext device udisks actually created (e.g.
    ``/dev/mapper/<label>``).  A volume is absent when its container is locked
    or discovery failed; the fix then shows udisks's default name with a
    caveat."""
    polkit_rules: Mapping[str, AuthRuleBlock] = field(
        default_factory=dict[str, AuthRuleBlock],
    )
    """System user → the polkit rule block authorizing that user.  A user is
    absent when no volume declares a ``mount`` section."""
    newest_snapshots: Mapping[str, str | None] = field(
        default_factory=dict[str, str | None],
    )
    """Sync endpoint slug → name of its newest snapshot, ``None`` when it has
    none.  An endpoint is absent when its snapshots could not be listed; the
    fix then names a placeholder for the user to fill in."""


def polkit_user(
    vol: LocalVolume | RemoteVolume,
    resolved_endpoints: ResolvedEndpoints,
    local_user: str,
) -> str:
    """
    Return the system user the polkit rule must authorize to mount *vol*.

    The SSH user of a remote volume's endpoint, or *local_user* for a local
    volume and for a remote one whose endpoint sets no user.
    """
    match vol:
        case RemoteVolume():
            ep = resolved_endpoints.get(vol.slug)
            return (ep.server.user if ep is not None else None) or local_user
        case LocalVolume():
            return local_user
