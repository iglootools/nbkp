"""
Preflight checks: observe volumes, endpoints and syncs, then interpret them.

This package's public interface: other modules (``run``, ``sync``,
``cliwiring``, ``snapshots``) import from ``nbkp.preflight`` rather than from
its submodules (``status``, ``severity``, ``strictness``, …),
which are implementation details. Presentation is not re-exported here, so
importing ``nbkp.preflight`` never loads Rich: display code imports
``nbkp.preflight.output`` explicitly.
"""

from nbkp.preflight.checks import check_all_syncs, check_step_count
from nbkp.preflight.endpoint_checks import (
    observe_destination_endpoint,
    observe_source_endpoint,
)
from nbkp.preflight.issues import Layer, RemediationFacts, TroubleshootIssue
from nbkp.preflight.packages import backup_tools_on
from nbkp.preflight.severity import (
    PreflightErrorKind,
    severity_for_error,
    severity_for_errors,
)
from nbkp.preflight.snapshot_checks import (
    probe_filesystem_type,
    probe_reflink_support,
)
from nbkp.preflight.status import (
    INACTIVE_DST_ENDPOINT_ERRORS,
    INACTIVE_SRC_ENDPOINT_ERRORS,
    INACTIVE_SSH_ERRORS,
    INACTIVE_SYNC_ERRORS,
    INACTIVE_VOLUME_ERRORS,
    DestinationEndpointDiagnostics,
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
    DestinationEndpointWarningKind,
    HostToolCapabilities,
    LatestSymlinkState,
    MountCapabilities,
    MountToolCapabilities,
    PreflightResult,
    SnapshotDirsDiagnostics,
    SourceCaptureDiagnostics,
    SourceEndpointDiagnostics,
    SourceEndpointErrorKind,
    SourceEndpointStatus,
    SshEndpointDiagnostics,
    SshEndpointErrorKind,
    SshEndpointStatus,
    SshEndpointToolNeeds,
    StagingDiagnostics,
    SyncErrorKind,
    SyncStatus,
    VolumeCapabilities,
    VolumeDiagnostics,
    VolumeErrorKind,
    VolumeStatus,
    ZfsDiagnostics,
)
from nbkp.preflight.strictness import aborts_run, has_fatal_errors, is_fatal
from nbkp.preflight.suggestions import (
    InPlaceSnapshotsSuggestion,
    StrongerEngineSuggestion,
    Suggestion,
    find_suggestions,
    suggest_in_place_snapshots,
    suggest_stronger_engines,
)
from nbkp.preflight.troubleshoot import collect_issues, gather_remediation_facts
from nbkp.preflight.volume_checks import (
    check_volume_capabilities,
    observe_ssh_endpoint,
    observe_volume,
)
from nbkp.preflight.warnings import BetaEngineWarning, find_warnings

__all__ = [
    "INACTIVE_DST_ENDPOINT_ERRORS",
    "INACTIVE_SRC_ENDPOINT_ERRORS",
    "INACTIVE_SSH_ERRORS",
    "INACTIVE_SYNC_ERRORS",
    "INACTIVE_VOLUME_ERRORS",
    "BetaEngineWarning",
    "DestinationEndpointDiagnostics",
    "DestinationEndpointErrorKind",
    "DestinationEndpointStatus",
    "DestinationEndpointWarningKind",
    "HostToolCapabilities",
    "InPlaceSnapshotsSuggestion",
    "LatestSymlinkState",
    "Layer",
    "MountCapabilities",
    "MountToolCapabilities",
    "PreflightErrorKind",
    "PreflightResult",
    "RemediationFacts",
    "SnapshotDirsDiagnostics",
    "SourceCaptureDiagnostics",
    "SourceEndpointDiagnostics",
    "SourceEndpointErrorKind",
    "SourceEndpointStatus",
    "SshEndpointDiagnostics",
    "SshEndpointErrorKind",
    "SshEndpointStatus",
    "SshEndpointToolNeeds",
    "StagingDiagnostics",
    "StrongerEngineSuggestion",
    "Suggestion",
    "SyncErrorKind",
    "SyncStatus",
    "TroubleshootIssue",
    "VolumeCapabilities",
    "VolumeDiagnostics",
    "VolumeErrorKind",
    "VolumeStatus",
    "ZfsDiagnostics",
    "aborts_run",
    "backup_tools_on",
    "check_all_syncs",
    "check_step_count",
    "check_volume_capabilities",
    "collect_issues",
    "find_suggestions",
    "find_warnings",
    "gather_remediation_facts",
    "has_fatal_errors",
    "is_fatal",
    "observe_destination_endpoint",
    "observe_source_endpoint",
    "observe_ssh_endpoint",
    "observe_volume",
    "probe_filesystem_type",
    "probe_reflink_support",
    "severity_for_error",
    "severity_for_errors",
    "suggest_in_place_snapshots",
    "suggest_stronger_engines",
]
