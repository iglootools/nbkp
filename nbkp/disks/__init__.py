"""
Volume mount lifecycle management.

This package's public interface: other modules (``preflight``, ``cliwiring``,
``run``, ``demo``) import from ``nbkp.disks`` rather than from its
submodules (``mounting``, ``session``, ``plan``, …), which are
implementation details. Presentation (Rich tables, icons) is not re-exported
here, so importing ``nbkp.disks`` never loads Rich: display code imports
``nbkp.disks.output`` explicitly.
"""

from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.plan import (
    PlanReason,
    PlanReasonKind,
    VolumePlan,
    plan_incomplete,
)
from nbkp.disks.selection import format_volume_name, mount_count, unknown_volume_names
from nbkp.disks.session import (
    MountedSession,
    MountObserver,
    SessionPorts,
    managed_mount,
    managed_session,
    mount_phase,
)
from nbkp.disks.severity import (
    any_umount_fatal,
    device_fail_severity,
    luks_fail_severity,
    mount_result_severity,
    mounted_fail_severity,
    umount_result_severity,
)
from nbkp.disks.status import (
    ProbeEndFn,
    VolumeStatus,
    managed_volumes,
    probe_volume_statuses,
)
from nbkp.mountengine.capabilities import MountCapabilities, MountToolCapabilities
from nbkp.mountengine.observation import (
    MountObservation,
    apply_effective_paths,
    build_mount_observations,
)
from nbkp.mountengine.restore import KeepReason
from nbkp.mountengine.results import (
    LifecycleFailure,
    LifecycleStep,
    MountFailureKind,
    MountResult,
    UmountFailureKind,
    UmountResult,
    any_failed,
    refused_by_polkit,
)
from nbkp.mountengine.udisks.auth import (
    POLKIT_RULES_PATH,
    AuthRuleBlock,
    AuthRules,
    generate_auth_rules,
    generate_polkit_rules,
)
from nbkp.mountengine.udisks.checks import (
    check_mount_capabilities,
    check_mount_status,
    probe_mount_tools,
)
from nbkp.mountengine.udisks.commands import (
    build_lock_command,
    build_mount_command,
    build_unlock_command,
    build_unmount_command,
    cleartext_mapper_name,
)
from nbkp.mountengine.udisks.detection import (
    ActiveMount,
    DeviceProbeError,
    detect_device_present,
    discover_cleartext_device,
    find_mount,
    find_mountpoint,
    resolve_effective_path,
    resolve_target_device,
)
from nbkp.mountengine.udisks.lifecycle import mount_volume, umount_volume

__all__ = [
    "POLKIT_RULES_PATH",
    "ActiveMount",
    "AuthRuleBlock",
    "AuthRules",
    "DeviceProbeError",
    "KeepReason",
    "LifecycleFailure",
    "LifecycleStep",
    "MountCapabilities",
    "MountFailureKind",
    "MountObservation",
    "MountObserver",
    "MountResult",
    "MountToolCapabilities",
    "MountedSession",
    "PlanReason",
    "PlanReasonKind",
    "ProbeEndFn",
    "SessionPorts",
    "UmountFailureKind",
    "UmountResult",
    "VolumePlan",
    "VolumeStatus",
    "any_failed",
    "any_umount_fatal",
    "apply_effective_paths",
    "build_lock_command",
    "build_mount_command",
    "build_mount_observations",
    "build_unlock_command",
    "build_unmount_command",
    "check_mount_capabilities",
    "check_mount_status",
    "cleartext_mapper_name",
    "detect_device_present",
    "device_fail_severity",
    "discover_cleartext_device",
    "find_mount",
    "find_mountpoint",
    "format_volume_name",
    "generate_auth_rules",
    "generate_polkit_rules",
    "luks_fail_severity",
    "managed_mount",
    "managed_session",
    "managed_volumes",
    "mount_count",
    "mount_phase",
    "mount_result_severity",
    "mount_volume",
    "mount_volumes",
    "mounted_fail_severity",
    "plan_incomplete",
    "probe_mount_tools",
    "probe_volume_statuses",
    "refused_by_polkit",
    "resolve_effective_path",
    "resolve_target_device",
    "umount_result_severity",
    "umount_volume",
    "umount_volumes",
    "unknown_volume_names",
]
