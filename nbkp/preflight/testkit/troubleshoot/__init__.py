"""
Fake ``preflight troubleshoot`` data covering every preflight error.

Each scenario contributes its config entries and the statuses that exercise
them, so a new preflight error is one new :class:`Scenario` added to
``SCENARIOS``.  Errors are distributed across the 4-layer hierarchy:

- SSH endpoint level: tool availability, reachability, location exclusion
- Volume level: sentinel, mount config/state
- Sync endpoint level: endpoint sentinel, dirs, symlinks, writability,
  capability-gated errors
- Sync level: disabled, program or credential missing, service unavailable,
  latest → /dev/null interpretation
"""

from dataclasses import replace

from nbkp.config import Config, SyncEndpoint
from nbkp.config.testkit import base_ssh_endpoints, base_volumes
from nbkp.identity.findings import IdentityFindings
from nbkp.identity.lock_update import LockUpdate
from nbkp.identity.look import VolumeLook, VolumeLookKind
from nbkp.lockfile import Lock
from nbkp.preflight.status.result import PreflightResult
from nbkp.preflight.testkit.common import assemble_preflight_result, demo_ssh_statuses
from nbkp.preflight.testkit.troubleshoot.host_tools import (
    ANOTHER_REPOSITORY,
    BTRFS_NOT_DETECTED,
    CONFIG_FILE_REFUSED,
    CREDENTIAL_MISSING,
    ENGINE_EXTRA_MISSING,
    HOST_TOOL_ERRORS,
    MOVED_DATABASE,
    PROGRAM_MISSING,
    PROGRAM_TOO_OLD,
    RSYNC_MISSING,
    RSYNC_TOO_OLD,
    SERVICE_LOCAL_FOLDER,
    SERVICE_REFUSED,
    SERVICE_UNAVAILABLE,
    TOOLS_MISSING,
)
from nbkp.preflight.testkit.troubleshoot.ids import (
    CLOUD_FOLDER_CONFLICTS,
    ID_CONFLICTS,
    LOCK_NOT_WRITTEN,
)
from nbkp.preflight.testkit.troubleshoot.in_place_snapshots import (
    IN_PLACE_SNAPSHOTS_ISSUES,
)
from nbkp.preflight.testkit.troubleshoot.mounts import (
    APFS_MOUNT_FAILED,
    APFS_NOT_SET_UP,
    APFS_PASSPHRASE_ID_MISSING,
    FSCRYPT_MISSING,
    FSCRYPT_MOUNT_FAILED,
    FSCRYPT_NOT_SET_UP,
    GOCRYPTFS_FOLDER_NOT_FOUND,
    GOCRYPTFS_MISSING,
    GOCRYPTFS_MOUNT_FAILED,
    IMAGE_ATTACH_FAILED,
    IMAGE_MOUNTED_ELSEWHERE,
    IMAGE_NOT_MACOS,
    IMAGE_OLD_MACOS,
    IMAGE_UNLOCK_FAILED,
    IMAGE_VOLUME_MISMATCH,
    IMAGE_VOLUME_UNLOCK_FAILED,
    IMAGE_VOLUME_UUID_MISSING,
    INNER_PARTITION_NO_PYTHON,
    INNER_PARTITION_NOT_FOUND,
    LVM_MODULE_MISSING,
    LVM_VOLUME_NOT_FOUND,
    MOUNT_ATTACH_FAILED,
    MOUNT_BTRFS_SUBVOLRM,
    MOUNT_DEVICE_MISSING,
    MOUNT_DRIVE_MISMATCH,
    MOUNT_DRIVE_UNREADABLE,
    MOUNT_ENCRYPTED,
    MOUNT_FSTAB_MISMATCH,
    MOUNT_IMAGE_GONE,
    MOUNT_IMAGE_LEFT_OPEN,
    MOUNT_IMAGE_MISMATCH,
    MOUNT_IMAGE_UNREADABLE,
    MOUNT_LUKS_FAILED,
    MOUNT_MOUNT_FAILED,
    MOUNT_NO_PASSPHRASE,
    MOUNT_NOT_SET_UP,
    MOUNT_POLKIT_REFUSED,
    MOUNT_UNENCRYPTED,
    VERACRYPT_IMAGE_UNLOCK_FAILED,
    VERACRYPT_MISSING,
    VERACRYPT_NOT_SET_UP,
    VERACRYPT_UNLOCK_FAILED,
    VERACRYPT_UNSUPPORTED,
)
from nbkp.preflight.testkit.troubleshoot.permissions import (
    BTRFS_PERMISSIONS,
    HARDLINK_PERMISSIONS,
    NO_SNAPSHOT_PERMISSIONS,
)
from nbkp.preflight.testkit.troubleshoot.reachability import (
    DISABLED_SYNC,
    LOCATION_EXCLUDED,
    MISSING_SENTINELS,
    NOT_LINUX,
    STANDALONE_ENDPOINTS,
    UNAVAILABLE_VOLUMES,
    UNREADABLE_SENTINELS,
)
from nbkp.preflight.testkit.troubleshoot.scenario import (
    LAPTOP_SRC,
    Scenario,
    ScenarioStatuses,
    shared_statuses,
)
from nbkp.preflight.testkit.troubleshoot.snapshots import (
    BTRFS_MOUNT_ISSUES,
    DRY_RUN_PENDING,
    DST_LATEST_INVALID,
    DST_LATEST_MISSING,
    FS_TYPE_UNKNOWN,
    HARDLINK_ISSUES,
    LATEST_SNAPSHOT_WRITABLE,
    LATEST_UNREADABLE,
    PERMISSIONS_IGNORED,
    PERMISSIONS_NOT_KEPT,
    REFLINK_ISSUES,
    SNAPSHOT_NAMES_REFUSED,
    SOURCE_LATEST_MISSING,
    SRC_DEVNULL_NO_UPSTREAM,
    SRC_LATEST_INVALID,
    ZFS_ISSUES,
)

# In the order the syncs are listed by the troubleshoot output.
SCENARIOS: tuple[Scenario, ...] = (
    STANDALONE_ENDPOINTS,
    DISABLED_SYNC,
    UNAVAILABLE_VOLUMES,
    MISSING_SENTINELS,
    UNREADABLE_SENTINELS,
    CLOUD_FOLDER_CONFLICTS,
    ID_CONFLICTS,
    LOCK_NOT_WRITTEN,
    RSYNC_MISSING,
    PROGRAM_MISSING,
    PROGRAM_TOO_OLD,
    SERVICE_UNAVAILABLE,
    CREDENTIAL_MISSING,
    CONFIG_FILE_REFUSED,
    ENGINE_EXTRA_MISSING,
    SERVICE_LOCAL_FOLDER,
    SERVICE_REFUSED,
    ANOTHER_REPOSITORY,
    MOVED_DATABASE,
    BTRFS_NOT_DETECTED,
    BTRFS_MOUNT_ISSUES,
    TOOLS_MISSING,
    HARDLINK_ISSUES,
    SNAPSHOT_NAMES_REFUSED,
    REFLINK_ISSUES,
    ZFS_ISSUES,
    IN_PLACE_SNAPSHOTS_ISSUES,
    RSYNC_TOO_OLD,
    SOURCE_LATEST_MISSING,
    DRY_RUN_PENDING,
    LOCATION_EXCLUDED,
    NOT_LINUX,
    BTRFS_PERMISSIONS,
    HARDLINK_PERMISSIONS,
    NO_SNAPSHOT_PERMISSIONS,
    MOUNT_ENCRYPTED,
    MOUNT_UNENCRYPTED,
    MOUNT_BTRFS_SUBVOLRM,
    MOUNT_DEVICE_MISSING,
    MOUNT_DRIVE_MISMATCH,
    MOUNT_DRIVE_UNREADABLE,
    MOUNT_NOT_SET_UP,
    MOUNT_FSTAB_MISMATCH,
    MOUNT_LUKS_FAILED,
    MOUNT_MOUNT_FAILED,
    MOUNT_POLKIT_REFUSED,
    INNER_PARTITION_NO_PYTHON,
    INNER_PARTITION_NOT_FOUND,
    LVM_MODULE_MISSING,
    LVM_VOLUME_NOT_FOUND,
    MOUNT_ATTACH_FAILED,
    IMAGE_VOLUME_MISMATCH,
    IMAGE_VOLUME_UNLOCK_FAILED,
    IMAGE_VOLUME_UUID_MISSING,
    MOUNT_IMAGE_GONE,
    MOUNT_IMAGE_LEFT_OPEN,
    MOUNT_IMAGE_MISMATCH,
    MOUNT_IMAGE_UNREADABLE,
    IMAGE_NOT_MACOS,
    IMAGE_OLD_MACOS,
    IMAGE_MOUNTED_ELSEWHERE,
    IMAGE_ATTACH_FAILED,
    VERACRYPT_IMAGE_UNLOCK_FAILED,
    FSCRYPT_MISSING,
    FSCRYPT_MOUNT_FAILED,
    FSCRYPT_NOT_SET_UP,
    GOCRYPTFS_FOLDER_NOT_FOUND,
    GOCRYPTFS_MISSING,
    GOCRYPTFS_MOUNT_FAILED,
    VERACRYPT_MISSING,
    VERACRYPT_NOT_SET_UP,
    VERACRYPT_UNSUPPORTED,
    VERACRYPT_UNLOCK_FAILED,
    IMAGE_UNLOCK_FAILED,
    APFS_PASSPHRASE_ID_MISSING,
    APFS_MOUNT_FAILED,
    APFS_NOT_SET_UP,
    DST_LATEST_MISSING,
    DST_LATEST_INVALID,
    SRC_LATEST_INVALID,
    LATEST_UNREADABLE,
    SRC_DEVNULL_NO_UPSTREAM,
    HOST_TOOL_ERRORS,
    MOUNT_NO_PASSPHRASE,
    FS_TYPE_UNKNOWN,
    LATEST_SNAPSHOT_WRITABLE,
    PERMISSIONS_NOT_KEPT,
    PERMISSIONS_IGNORED,
)


def troubleshoot_config() -> Config:
    """Return the config of every scenario, as loading its files gives it."""
    return troubleshoot_file_config().with_in_place_snapshots()


def troubleshoot_file_config() -> Config:
    """
    Return the base config plus every scenario's entries.

    Each sync needs a unique destination endpoint, and each endpoint a unique
    (volume, subdir) pair, so most scenarios bring a volume of their own.
    """
    return Config(
        ssh_endpoints={
            **base_ssh_endpoints(),
            **{ep.slug: ep for s in SCENARIOS for ep in s.ssh_endpoints},
        },
        volumes={
            **base_volumes(),
            **{vol.slug: vol for s in SCENARIOS for vol in s.volumes},
        },
        sync_endpoints={
            LAPTOP_SRC: SyncEndpoint(slug=LAPTOP_SRC, volume="laptop"),
            **{ep.slug: ep for s in SCENARIOS for ep in s.sync_endpoints},
        },
        services={svc.slug: svc for s in SCENARIOS for svc in s.services},
        syncs={sync.slug: sync for s in SCENARIOS for sync in s.syncs},
    )


def troubleshoot_data(config: Config) -> PreflightResult:
    """
    Return the statuses of every scenario.

    Against *config* from :func:`troubleshoot_config`.
    """
    shared = shared_statuses(config)
    results: list[ScenarioStatuses] = [s.statuses(config, shared) for s in SCENARIOS]
    vol_statuses = {
        vs.slug: vs
        for vs in (*shared.reported_volumes, *(v for r in results for v in r.volumes))
    }
    sync_statuses = {ss.slug: ss for r in results for ss in r.syncs}
    result = assemble_preflight_result(
        vol_statuses,
        sync_statuses,
        # The troubleshoot output collects the other SSH statuses from the
        # statuses embedding them.
        ssh_endpoint_statuses={
            **{ssh.slug: ssh for r in results for ssh in r.standalone_ssh_endpoints},
            **demo_ssh_statuses(vol_statuses, sync_statuses),
        },
    )
    return replace(
        result,
        identity=IdentityFindings(
            tuple(
                VolumeLook(c.volume_slug, VolumeLookKind.READY, places=(c.look,))
                for r in results
                for c in r.place_conflicts
                if c.look.is_volume
            ),
            LockUpdate(
                Lock(),
                places=tuple(c for r in results for c in r.place_conflicts),
                services=tuple(c for r in results for c in r.service_conflicts),
                sources=tuple(c for r in results for c in r.source_conflicts),
            ),
        ),
    )
