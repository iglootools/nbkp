"""Human and JSON rendering of what the disk commands found and did."""

from nbkp.disks.output.check import (
    drive_check_json,
    format_drive_check,
    format_field_check,
)
from nbkp.disks.output.create import creation_json, format_creation
from nbkp.disks.output.detect import detection_json, format_detection
from nbkp.disks.output.fix import fix_json, format_fix
from nbkp.disks.output.lifecycle import (
    build_mount_status_table,
    build_volume_status_table,
    error_label,
    format_plan_line,
    format_volume_status_label,
    mount_failure_detail,
    mount_result_json,
    mount_state_icon,
    plan_json,
    umount_detail,
    umount_failure_detail,
    umount_failure_warning,
    umount_result_json,
    volume_status_detail,
    volume_status_json,
)

__all__ = [
    "build_mount_status_table",
    "build_volume_status_table",
    "creation_json",
    "detection_json",
    "drive_check_json",
    "error_label",
    "fix_json",
    "format_creation",
    "format_detection",
    "format_drive_check",
    "format_field_check",
    "format_fix",
    "format_plan_line",
    "format_volume_status_label",
    "mount_failure_detail",
    "mount_result_json",
    "mount_state_icon",
    "plan_json",
    "umount_detail",
    "umount_failure_detail",
    "umount_failure_warning",
    "umount_result_json",
    "volume_status_detail",
    "volume_status_json",
]
