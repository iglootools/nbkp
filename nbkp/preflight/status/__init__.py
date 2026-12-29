"""
Runtime status types for the 4-layer preflight error model.

Capabilities are probed at the level where they physically exist,
but interpreted as errors at the level where the requirement originates.
For example: ``has_btrfs`` is probed at the SSH endpoint level (it's a host
tool), ``is_btrfs_filesystem`` is probed at the volume level (it's a
filesystem property), but both become errors at the sync endpoint level
(because the endpoint config determines whether btrfs is needed).

4-layer error hierarchy:

1. **SSH Endpoint** — Reachability, host tool availability
2. **Volume** — Sentinel, mount config/state, filesystem properties
3. **Sync Endpoint** — Endpoint sentinel, dirs, symlinks, writability,
   capability-gated errors
4. **Sync** — Disabled, ``latest → /dev/null`` interpretation

Each lower layer gates the next: SSH endpoint must be active for volume
checks to run, volume must be active for endpoint checks, etc.

One module per layer — :mod:`.ssh`, :mod:`.volume`, :mod:`.endpoint`,
:mod:`.sync` — each holding the layer's error enum, its ``INACTIVE_*`` set,
diagnostics and status models, and the interpretation of diagnostics into
errors; :mod:`.result` holds :class:`PreflightResult`.  Each layer depends
only on the ones below it (ssh ← volume ← endpoint ← sync ← result).
"""

# The mount models are part of the diagnostics (``VolumeCapabilities``,
# ``SshEndpointDiagnostics``) and were always reachable from here; they are
# defined in ``nbkp.disks``.
from nbkp.disks import MountCapabilities, MountToolCapabilities
from nbkp.preflight.status.endpoint import (
    INACTIVE_DST_ENDPOINT_ERRORS,
    INACTIVE_SRC_ENDPOINT_ERRORS,
    DestinationEndpointDiagnostics,
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
    DestinationEndpointWarningKind,
    LatestSymlinkState,
    SnapshotDirsDiagnostics,
    SourceCaptureDiagnostics,
    SourceEndpointDiagnostics,
    SourceEndpointErrorKind,
    SourceEndpointStatus,
    StagingDiagnostics,
    ZfsDiagnostics,
)
from nbkp.preflight.status.result import PreflightResult
from nbkp.preflight.status.ssh import (
    INACTIVE_SSH_ERRORS,
    HostToolCapabilities,
    SshEndpointDiagnostics,
    SshEndpointErrorKind,
    SshEndpointStatus,
    SshEndpointToolNeeds,
    SshEndpointWarningKind,
)
from nbkp.preflight.status.sync import INACTIVE_SYNC_ERRORS, SyncErrorKind, SyncStatus
from nbkp.preflight.status.volume import (
    INACTIVE_VOLUME_ERRORS,
    VolumeCapabilities,
    VolumeDiagnostics,
    VolumeErrorKind,
    VolumeStatus,
)

__all__ = [
    "INACTIVE_DST_ENDPOINT_ERRORS",
    "INACTIVE_SRC_ENDPOINT_ERRORS",
    "INACTIVE_SSH_ERRORS",
    "INACTIVE_SYNC_ERRORS",
    "INACTIVE_VOLUME_ERRORS",
    "DestinationEndpointDiagnostics",
    "DestinationEndpointErrorKind",
    "DestinationEndpointStatus",
    "DestinationEndpointWarningKind",
    "HostToolCapabilities",
    "LatestSymlinkState",
    "MountCapabilities",
    "MountToolCapabilities",
    "PreflightResult",
    "SnapshotDirsDiagnostics",
    "SourceCaptureDiagnostics",
    "SourceEndpointDiagnostics",
    "SourceEndpointErrorKind",
    "SourceEndpointStatus",
    "SshEndpointDiagnostics",
    "SshEndpointErrorKind",
    "SshEndpointStatus",
    "SshEndpointToolNeeds",
    "SshEndpointWarningKind",
    "StagingDiagnostics",
    "SyncErrorKind",
    "SyncStatus",
    "VolumeCapabilities",
    "VolumeDiagnostics",
    "VolumeErrorKind",
    "VolumeStatus",
    "ZfsDiagnostics",
]
