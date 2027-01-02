"""
Volume mount lifecycle management.

This package's public interface: other modules (``preflight``, ``cliwiring``,
``run``, ``demo``) import from ``nbkp.disks`` rather than from its
submodules (``mounting``, ``session``, ``plan``, …), which are
implementation details. Presentation (Rich tables, icons) is not re-exported
here, so importing ``nbkp.disks`` never loads Rich: display code imports
``nbkp.disks.output`` explicitly.
"""

from nbkp.disks.attached import disks_of_host
from nbkp.disks.check import DriveCheck, DriveCheckKind, check_failed, read_drive
from nbkp.disks.create import creation_scripts, plan_creation
from nbkp.disks.fix import fixable, not_fixable
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.plan import (
    PlanReason,
    PlanReasonKind,
    VolumePlan,
    plan_incomplete,
)
from nbkp.disks.probing import host_of
from nbkp.disks.selection import format_volume_name, mount_count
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
    mount_result_severity,
    mounted_fail_severity,
    umount_result_severity,
    unlocked_fail_severity,
)
from nbkp.disks.status import (
    ProbeEndFn,
    VolumeStatus,
    managed_volumes,
    probe_volume_statuses,
)
from nbkp.mountengine.capabilities import MountCapabilities, MountToolCapabilities
from nbkp.mountengine.engines import engine_of, probe_mount_tools
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.macos import OLDEST_SUPPORTED_MACOS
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
    UdisksFeature,
    generate_polkit_rules,
)
from nbkp.mountengine.udisks.checks import TCRYPT_CONF
from nbkp.mountengine.udisks.commands import (
    build_attach_command,
    build_detach_command,
    cleartext_mapper_name,
)
from nbkp.mountengine.udisks.detection import (
    container_device,
    find_left_over,
    resolve_target_device,
)
from nbkp.mountengine.udisks.device import (
    InnerPartition,
    LogicalVolumeDevice,
    LoopDevice,
)
from nbkp.mountengine.udisks.left_over import LeftOver
from nbkp.mountengine.veracrypt.checks import OLDEST_SUPPORTED_VERACRYPT, VERACRYPT
from nbkp.mountengine.veracrypt.engine import build_open_options

__all__ = [
    "OLDEST_SUPPORTED_MACOS",
    "OLDEST_SUPPORTED_VERACRYPT",
    "POLKIT_RULES_PATH",
    "TCRYPT_CONF",
    "VERACRYPT",
    "AuthRuleBlock",
    "DeviceProbeError",
    "DriveCheck",
    "DriveCheckKind",
    "InnerPartition",
    "KeepReason",
    "LeftOver",
    "LifecycleFailure",
    "LifecycleStep",
    "LogicalVolumeDevice",
    "LoopDevice",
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
    "UdisksFeature",
    "UmountFailureKind",
    "UmountResult",
    "VolumePlan",
    "VolumeStatus",
    "any_failed",
    "any_umount_fatal",
    "apply_effective_paths",
    "build_attach_command",
    "build_detach_command",
    "build_mount_observations",
    "build_open_options",
    "check_failed",
    "cleartext_mapper_name",
    "container_device",
    "creation_scripts",
    "device_fail_severity",
    "disks_of_host",
    "engine_of",
    "find_left_over",
    "fixable",
    "format_volume_name",
    "generate_polkit_rules",
    "host_of",
    "managed_mount",
    "managed_session",
    "managed_volumes",
    "mount_count",
    "mount_phase",
    "mount_result_severity",
    "mount_volumes",
    "mounted_fail_severity",
    "not_fixable",
    "plan_creation",
    "plan_incomplete",
    "probe_mount_tools",
    "probe_volume_statuses",
    "read_drive",
    "refused_by_polkit",
    "resolve_target_device",
    "umount_result_severity",
    "umount_volumes",
    "unlocked_fail_severity",
]
