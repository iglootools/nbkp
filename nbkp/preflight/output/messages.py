"""
The sentence each preflight problem kind is shown as.

The kinds' values are stable tokens that scripts match on in JSON output;
the wording lives here, so it can change without breaking them. One table
per enum: two kinds of different enums can share a token, and a ``StrEnum``
member hashes as its value, so a single table would merge them.
"""

from collections.abc import Iterable

from nbkp.fsprotocol import (
    DESTINATION_SENTINEL,
    LATEST_LINK,
    SNAPSHOTS_DIR,
    SOURCE_SENTINEL,
    STAGING_DIR,
    VOLUME_SENTINEL,
)
from nbkp.lockfile import LOCK_FILE
from nbkp.preflight.severity import PreflightErrorKind, PreflightWarningKind
from nbkp.preflight.status import (
    DestinationEndpointErrorKind,
    DestinationEndpointWarningKind,
    SourceEndpointErrorKind,
    SshEndpointErrorKind,
    SshEndpointWarningKind,
    SyncErrorKind,
    VolumeErrorKind,
)

_VOLUME: dict[VolumeErrorKind, str] = {
    VolumeErrorKind.VOLUME_NOT_MOUNTED: "volume not mounted",
    VolumeErrorKind.SENTINEL_NOT_FOUND: f"{VOLUME_SENTINEL} volume sentinel not found",
    VolumeErrorKind.SENTINEL_UNREADABLE: (
        f"cannot tell whether the {VOLUME_SENTINEL} volume sentinel exists"
    ),
    VolumeErrorKind.DEVICE_NOT_PRESENT: "device not plugged in",
    VolumeErrorKind.DRIVE_NOT_SET_UP: "drive not set up yet: its config has no UUID",
    VolumeErrorKind.DRIVE_MISMATCH: "drive is not what the config says",
    VolumeErrorKind.DRIVE_UNREADABLE: "cannot read the drives, to compare this one",
    VolumeErrorKind.ID_CONFLICT: f"its id is missing, or not the one of {LOCK_FILE}",
    VolumeErrorKind.ID_UNKNOWN: "cannot tell which drive it is",
    VolumeErrorKind.IMAGE_NOT_FOUND: "disk image or encrypted folder not found",
    VolumeErrorKind.IMAGE_NOT_ON_VOLUME: (
        "disk image or encrypted folder is gone from its volume, which is mounted"
    ),
    VolumeErrorKind.IMAGE_UNREADABLE: (
        "cannot tell whether the disk image or encrypted folder exists"
    ),
    VolumeErrorKind.ATTACH_FAILED: "failed to attach disk image",
    VolumeErrorKind.IMAGE_LEFT_OPEN: (
        "disk image is still open from before its drive was pulled out"
    ),
    VolumeErrorKind.IMAGE_MISMATCH: "disk image does not hold the configured UUID",
    VolumeErrorKind.VOLUME_UUID_MISSING: (
        "disk image holds several volumes, but no volume-uuid is set"
    ),
    VolumeErrorKind.UNLOCK_FAILED: "failed to unlock encrypted volume",
    VolumeErrorKind.LOGICAL_VOLUME_NOT_FOUND: (
        "no such logical volume in the configured device"
    ),
    VolumeErrorKind.PARTITION_NOT_FOUND: (
        "no partition with the configured volume-uuid in the encrypted volume"
    ),
    VolumeErrorKind.MOUNT_FAILED: "failed to mount volume",
    VolumeErrorKind.VOLUME_MOUNTED_ELSEWHERE: (
        "volume mounted elsewhere than at its configured path"
    ),
    VolumeErrorKind.PASSPHRASE_ID_MISSING: "encrypted, but its passphrase is not named",
    VolumeErrorKind.PASSPHRASE_NOT_AVAILABLE: "passphrase not available",
    VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH: (
        "no fstab entry maps the device to the configured path"
    ),
    VolumeErrorKind.POLKIT_RULES_MISSING: "polkit rules not configured",
    VolumeErrorKind.SSH_ENDPOINT_INACTIVE: "ssh endpoint inactive",
}

_SSH_ENDPOINT: dict[SshEndpointErrorKind, str] = {
    SshEndpointErrorKind.UNREACHABLE: "unreachable",
    SshEndpointErrorKind.LOCATION_EXCLUDED: "excluded by location filter",
    SshEndpointErrorKind.AUTH_FAILED: (
        "ssh authentication or host key verification failed"
    ),
    SshEndpointErrorKind.NOT_LINUX: "not a Linux host, the only kind supported",
    SshEndpointErrorKind.RSYNC_NOT_FOUND: "rsync not found",
    SshEndpointErrorKind.RSYNC_TOO_OLD: "rsync too old (3.1+ required)",
    SshEndpointErrorKind.BTRFS_NOT_FOUND: "btrfs not found",
    SshEndpointErrorKind.ZFS_NOT_FOUND: "zfs not found",
    SshEndpointErrorKind.STAT_NOT_FOUND: "stat not found",
    SshEndpointErrorKind.FINDMNT_NOT_FOUND: "findmnt not found",
    SshEndpointErrorKind.UDISKSCTL_NOT_FOUND: "udisksctl not found",
    SshEndpointErrorKind.UDISKSD_NOT_RUNNING: "udisksd (udisks2 daemon) not running",
    SshEndpointErrorKind.LSBLK_NOT_FOUND: "lsblk not found",
    SshEndpointErrorKind.UDEVADM_NOT_FOUND: "udevadm not found",
    SshEndpointErrorKind.STDIO_BRIDGE_NOT_FOUND: "systemd-stdio-bridge not found",
    SshEndpointErrorKind.TCRYPT_NOT_ENABLED: (
        "udisks is not set up to unlock VeraCrypt volumes"
    ),
    SshEndpointErrorKind.UDISKS_LVM_MODULE_MISSING: "udisks2 LVM module not installed",
    SshEndpointErrorKind.PYTHON_NOT_FOUND: "python3 not found",
    SshEndpointErrorKind.DISKUTIL_NOT_FOUND: (
        "diskutil not found: the volume's mount engine needs macOS"
    ),
    SshEndpointErrorKind.MACOS_TOO_OLD: "macOS too old for the volume's mount engine",
    SshEndpointErrorKind.FSCRYPT_NOT_FOUND: "fscrypt not found",
    SshEndpointErrorKind.FSCRYPT_NOT_SET_UP: (
        "fscrypt is not set up: /etc/fscrypt.conf does not exist"
    ),
    SshEndpointErrorKind.GOCRYPTFS_NOT_FOUND: "gocryptfs not found",
    SshEndpointErrorKind.FUSERMOUNT_NOT_FOUND: "fusermount3 not found",
    SshEndpointErrorKind.VERACRYPT_NOT_FOUND: "VeraCrypt not found",
    SshEndpointErrorKind.VERACRYPT_WITHOUT_FUSE_T: "VeraCrypt does not use FUSE-T",
    SshEndpointErrorKind.VERACRYPT_TOO_OLD: "VeraCrypt too old",
}

_SSH_ENDPOINT_WARNING: dict[SshEndpointWarningKind, str] = {
    SshEndpointWarningKind.UDISKS_BTRFS_MODULE_MISSING: (
        "udisks2 btrfs module not installed"
    ),
}

_DESTINATION_ENDPOINT_WARNING: dict[DestinationEndpointWarningKind, str] = {
    DestinationEndpointWarningKind.LATEST_SNAPSHOT_WRITABLE: (
        f"the snapshot {LATEST_LINK} points to is not read-only"
    ),
    DestinationEndpointWarningKind.PERMISSIONS_NOT_KEPT: (
        "the filesystem keeps no permissions, so each snapshot is a full copy"
    ),
    DestinationEndpointWarningKind.PERMISSIONS_IGNORED: (
        "the Windows drive keeps no permissions, so nbkp runs rsync with --no-perms"
    ),
}

_SYNC: dict[SyncErrorKind, str] = {
    SyncErrorKind.DISABLED: "disabled",
    SyncErrorKind.ENDPOINT_HOST_ERRORS: "a host this sync runs on has tool errors",
    SyncErrorKind.ENGINE_TOOL_UNAVAILABLE: "a program it runs is missing or too old",
    SyncErrorKind.CREDENTIAL_UNAVAILABLE: "a credential could not be retrieved",
    SyncErrorKind.SERVICE_REFUSED: "the service it talks to refuses access",
    SyncErrorKind.SERVICE_ID_CONFLICT: (
        f"the id of its cloud folder is missing, or not the one of {LOCK_FILE}"
    ),
    SyncErrorKind.SERVICE_SOURCE_CONFLICT: (
        f"{LOCK_FILE} has its cloud folder as the copy of another source"
    ),
    SyncErrorKind.SERVICE_SHARED_UNSAFELY: (
        "another sync writes to its cloud folder, and would delete its files"
    ),
    SyncErrorKind.SERVICE_REPOSITORY_NOT_CONFIRMED: (
        "the config does not give the id of the repository at its address"
    ),
    SyncErrorKind.CONFIG_FILE_REFUSED: "a configuration file it needs cannot be used",
    SyncErrorKind.SERVICE_LOCAL_FOLDER: (
        "its remote of rclone is a local folder, which needs a sync endpoint"
    ),
    SyncErrorKind.ENGINE_EXTRA_MISSING: "nbkp lacks a package this sync needs",
    SyncErrorKind.SERVICE_UNAVAILABLE: "the service it talks to does not answer",
    SyncErrorKind.LOCK_NOT_WRITTEN: f"its ids could not be written to {LOCK_FILE}",
    SyncErrorKind.SRC_EP_LATEST_DEVNULL_NO_UPSTREAM: (
        "source latest → /dev/null with no upstream sync in the run"
    ),
    SyncErrorKind.DRY_RUN_SRC_EP_SNAPSHOT_PENDING: (
        "source snapshot not yet available (dry-run; upstream has not run)"
    ),
    SyncErrorKind.SOURCE_ENDPOINT_INACTIVE: "source endpoint inactive",
    SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE: "destination endpoint inactive",
}

_SOURCE_ENDPOINT: dict[SourceEndpointErrorKind, str] = {
    SourceEndpointErrorKind.SENTINEL_NOT_FOUND: f"{SOURCE_SENTINEL} sentinel not found",
    SourceEndpointErrorKind.SENTINEL_UNREADABLE: (
        f"cannot tell whether the {SOURCE_SENTINEL} sentinel exists"
    ),
    SourceEndpointErrorKind.ID_CONFLICT: (
        f"its id is missing, or not the one of {LOCK_FILE}"
    ),
    SourceEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND: (
        f"{SNAPSHOTS_DIR}/ directory not found"
    ),
    SourceEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND: (
        f"{LATEST_LINK} symlink not found"
    ),
    SourceEndpointErrorKind.LATEST_SYMLINK_INVALID: (
        f"{LATEST_LINK} symlink target is invalid"
    ),
    SourceEndpointErrorKind.LATEST_SYMLINK_UNREADABLE: (
        f"{LATEST_LINK} symlink exists but cannot be read"
    ),
    SourceEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP: (
        "in-place snapshots not set up"
    ),
    SourceEndpointErrorKind.VOLUME_INACTIVE: "volume inactive",
}

_DESTINATION_ENDPOINT: dict[DestinationEndpointErrorKind, str] = {
    DestinationEndpointErrorKind.SENTINEL_NOT_FOUND: (
        f"{DESTINATION_SENTINEL} sentinel not found"
    ),
    DestinationEndpointErrorKind.SENTINEL_UNREADABLE: (
        f"cannot tell whether the {DESTINATION_SENTINEL} sentinel exists"
    ),
    DestinationEndpointErrorKind.ID_CONFLICT: (
        f"its id is missing, or not the one of {LOCK_FILE}"
    ),
    DestinationEndpointErrorKind.SOURCE_CONFLICT: (
        f"{LOCK_FILE} has it as the copy of another source"
    ),
    DestinationEndpointErrorKind.NOT_WRITABLE: "endpoint directory not writable",
    DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND: (
        f"{SNAPSHOTS_DIR}/ directory not found"
    ),
    DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_WRITABLE: (
        f"{SNAPSHOTS_DIR}/ directory not writable"
    ),
    DestinationEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND: (
        f"{LATEST_LINK} symlink not found"
    ),
    DestinationEndpointErrorKind.LATEST_SYMLINK_INVALID: (
        f"{LATEST_LINK} symlink target is invalid"
    ),
    DestinationEndpointErrorKind.LATEST_SYMLINK_UNREADABLE: (
        f"{LATEST_LINK} symlink exists but cannot be read"
    ),
    DestinationEndpointErrorKind.STAGING_NOT_FOUND: (
        f"{STAGING_DIR}/ directory not found"
    ),
    DestinationEndpointErrorKind.STAGING_NOT_BTRFS_SUBVOLUME: (
        f"{STAGING_DIR}/ is not a btrfs subvolume"
    ),
    DestinationEndpointErrorKind.STAGING_NOT_WRITABLE: (
        f"{STAGING_DIR}/ directory not writable"
    ),
    DestinationEndpointErrorKind.STAGING_NOT_ZFS_DATASET: (
        f"{STAGING_DIR}/ is not a mounted ZFS dataset"
    ),
    DestinationEndpointErrorKind.ZFS_SNAPDIR_NOT_HIDDEN: (
        "snapdir of the ZFS dataset is not hidden"
    ),
    DestinationEndpointErrorKind.ZFS_PERMISSIONS_MISSING: (
        "ZFS permissions missing on the dataset"
    ),
    DestinationEndpointErrorKind.SNAPSHOTS_NOT_ZFS_LINK: (
        f"{SNAPSHOTS_DIR} is not a symlink to where ZFS shows the snapshots"
    ),
    DestinationEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP: (
        "in-place snapshots not set up"
    ),
    DestinationEndpointErrorKind.FOLDER_NOT_BTRFS_SUBVOLUME: (
        "the folder is not a btrfs subvolume"
    ),
    DestinationEndpointErrorKind.FOLDER_NOT_OWNED: (
        "the folder belongs to another user, so btrfs refuses to snapshot it"
    ),
    DestinationEndpointErrorKind.FOLDER_NOT_ZFS_DATASET: (
        "the folder is not a mounted ZFS dataset"
    ),
    DestinationEndpointErrorKind.FOLDER_HOLDS_FILESYSTEMS: (
        "the folder holds other filesystems, which a snapshot leaves empty"
    ),
    DestinationEndpointErrorKind.VOL_NOT_BTRFS: "volume not on btrfs filesystem",
    DestinationEndpointErrorKind.VOL_FS_TYPE_UNKNOWN: (
        "could not determine the volume filesystem type"
    ),
    DestinationEndpointErrorKind.VOL_NOT_MOUNTED_USER_SUBVOL_RM: (
        "volume not mounted with user_subvol_rm_allowed"
    ),
    DestinationEndpointErrorKind.VOL_NO_HARDLINK_SUPPORT: (
        "volume filesystem does not support hard links"
    ),
    DestinationEndpointErrorKind.VOL_REFUSES_SNAPSHOT_NAMES: (
        "volume refuses the colons in the names of snapshots"
    ),
    DestinationEndpointErrorKind.VOL_NO_REFLINK_SUPPORT: (
        "volume filesystem does not support reflinks"
    ),
    DestinationEndpointErrorKind.VOLUME_INACTIVE: "volume inactive",
}


def format_problem(kind: PreflightErrorKind | PreflightWarningKind) -> str:
    """Return the lowercase phrase *kind* is shown as to the user."""
    match kind:
        case VolumeErrorKind():
            return _VOLUME[kind]
        case SshEndpointErrorKind():
            return _SSH_ENDPOINT[kind]
        case SshEndpointWarningKind():
            return _SSH_ENDPOINT_WARNING[kind]
        case SyncErrorKind():
            return _SYNC[kind]
        case SourceEndpointErrorKind():
            return _SOURCE_ENDPOINT[kind]
        case DestinationEndpointErrorKind():
            return _DESTINATION_ENDPOINT[kind]
        case DestinationEndpointWarningKind():
            return _DESTINATION_ENDPOINT_WARNING[kind]


def format_problems(
    kinds: Iterable[PreflightErrorKind | PreflightWarningKind],
) -> str:
    """Return the phrases of *kinds*, comma-separated, in their given order."""
    return ", ".join(format_problem(kind) for kind in kinds)
