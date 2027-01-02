"""Layer 2 — Volume: sentinel, mount config/state, filesystem properties."""

import enum

from pydantic import BaseModel, ConfigDict, computed_field

from nbkp.config import (
    BaseMountConfig,
    RemoteVolume,
    Volume,
    VolumeSlug,
    image_location,
)
from nbkp.disks import (
    DriveCheck,
    DriveCheckKind,
    MountCapabilities,
    MountFailureKind,
    check_failed,
)
from nbkp.preflight.status.ssh import SshEndpointStatus


class VolumeErrorKind(enum.StrEnum):
    """
    Errors of a volume.

    SSH reachability and host tool availability errors are ``SshEndpointErrorKind``s,
    not volume errors.
    """

    VOLUME_NOT_MOUNTED = enum.auto()
    # Mounted, but not at the volume's declared path
    VOLUME_MOUNTED_ELSEWHERE = enum.auto()

    SENTINEL_NOT_FOUND = enum.auto()
    # The sentinel may exist behind a directory nbkp cannot search: an
    # infrastructure error, never an expected-inactive skip.
    SENTINEL_UNREADABLE = enum.auto()

    DEVICE_NOT_PRESENT = enum.auto()
    # Its config has no UUID to find the drive by yet
    DRIVE_NOT_SET_UP = enum.auto()
    # Its drive, or the disk that the config names, is not what the config says
    DRIVE_MISMATCH = enum.auto()
    # What is on the host's drives could not be read, so nothing was compared
    DRIVE_UNREADABLE = enum.auto()
    # It has no id, or not the one that the lock has for it
    ID_CONFLICT = enum.auto()
    # Nothing could tell whether what is at its path is the drive of the config
    ID_UNKNOWN = enum.auto()
    # Its disk image does not exist
    IMAGE_NOT_FOUND = enum.auto()
    # Nor is it on the volume it should be on, though that one is mounted: the file was
    # moved or deleted, so never an expected-inactive skip
    IMAGE_NOT_ON_VOLUME = enum.auto()
    # It may exist behind a directory nbkp cannot search: never an
    # expected-inactive skip, as for the sentinel.
    IMAGE_UNREADABLE = enum.auto()
    ATTACH_FAILED = enum.auto()
    # Its drive was pulled out and is back, but what that left is still open
    IMAGE_LEFT_OPEN = enum.auto()
    # Its disk image does not hold the configured UUID
    IMAGE_MISMATCH = enum.auto()
    # Its disk image holds several volumes, and its config does not say which
    VOLUME_UUID_MISSING = enum.auto()
    UNLOCK_FAILED = enum.auto()
    # Its device does not hold the configured logical volume
    LOGICAL_VOLUME_NOT_FOUND = enum.auto()
    # No partition in its encrypted volume has the configured UUID
    PARTITION_NOT_FOUND = enum.auto()
    MOUNT_FAILED = enum.auto()
    # Encrypted, but its config names no passphrase
    PASSPHRASE_ID_MISSING = enum.auto()
    PASSPHRASE_NOT_AVAILABLE = enum.auto()

    # fstab config: fixed-path (Option A) mounts only
    FSTAB_MOUNTPOINT_MISMATCH = enum.auto()

    # Auth rules (polkit only — udisks has no sudoers path)
    POLKIT_RULES_MISSING = enum.auto()

    # Cascade — lower layer inactive
    SSH_ENDPOINT_INACTIVE = enum.auto()


INACTIVE_VOLUME_ERRORS: frozenset[VolumeErrorKind] = frozenset(
    {
        VolumeErrorKind.SENTINEL_NOT_FOUND,
        VolumeErrorKind.DEVICE_NOT_PRESENT,
        VolumeErrorKind.DRIVE_NOT_SET_UP,
        VolumeErrorKind.IMAGE_NOT_FOUND,
        VolumeErrorKind.VOLUME_NOT_MOUNTED,
        VolumeErrorKind.SSH_ENDPOINT_INACTIVE,
    },
)

OWN_NEEDS_VOLUME_ERRORS: frozenset[VolumeErrorKind] = frozenset(
    {VolumeErrorKind.ID_CONFLICT, VolumeErrorKind.ID_UNKNOWN},
)
"""What only stops the syncs that use the volume: the others still run."""


class VolumeCapabilities(BaseModel):
    """
    Volume-level capabilities, computed once per reachable volume.

    Host-level tool availability (rsync, btrfs, stat, findmnt) lives
    on ``HostToolCapabilities`` at the SSH endpoint level.  This model
    captures only volume-specific filesystem properties.
    """

    model_config = ConfigDict(frozen=True)

    sentinel_exists: bool
    is_btrfs_filesystem: bool | None
    """``None`` when the filesystem type probe failed: type unknown."""
    hardlink_supported: bool | None
    """``None`` when the filesystem type probe failed: support unknown."""
    reflink_supported: bool | None
    """Whether files can be cloned. ``None`` when the filesystem type is unknown."""
    btrfs_user_subvol_rm: bool
    may_refuse_colons: bool = False
    """Whether the filesystem is one that may refuse the names of snapshots, which each
    destination of hard-link snapshots then tries."""
    filesystem_type: str | None = None
    """What the host calls it, such as ``apfs``. ``None`` when that is unknown."""
    mount: MountCapabilities | None = None


class VolumeDiagnostics(BaseModel):
    """
    Observed state of a volume.

    Pure diagnostics — no interpretation of what constitutes an error.
    ``VolumeStatus.from_diagnostics`` translates these into
    ``VolumeErrorKind`` values.  SSH reachability and location exclusion
    live on ``SshEndpointDiagnostics``.
    """

    model_config = ConfigDict(frozen=True)

    capabilities: VolumeCapabilities | None = None
    """``None`` when the volume sentinel is missing and no mount config
    to probe (rare — usually at least sentinel_exists is set)."""
    sentinel_unreadable: str | None = None
    """Why the probe could not tell whether the volume sentinel exists (a
    directory on its path is not searchable), or ``None`` when it could."""
    drive: DriveCheck | None = None
    """How the drive compares with the config, for the drives of a Linux host."""


class VolumeStatus(BaseModel):
    """A volume's diagnostics, its SSH endpoint's status, and the errors they mean."""

    model_config = ConfigDict(frozen=True)

    slug: VolumeSlug
    config: Volume
    ssh_endpoint_status: SshEndpointStatus
    diagnostics: VolumeDiagnostics | None
    """``None`` when the SSH endpoint is inactive (unreachable or
    excluded)."""
    errors: list[VolumeErrorKind]

    @computed_field
    @property
    def active(self) -> bool:
        """Return whether the volume has no errors."""
        return not self.errors

    @staticmethod
    def from_diagnostics(
        slug: VolumeSlug,
        config: Volume,
        ssh_endpoint_status: SshEndpointStatus,
        diagnostics: VolumeDiagnostics | None,
    ) -> VolumeStatus:
        """
        Build the status from the diagnostics and the SSH endpoint's status.

        Only remote volumes cascade an unusable SSH endpoint: localhost is always
        reachable, and its tool errors surface at the sync level as
        ``SyncErrorKind.ENDPOINT_HOST_ERRORS`` instead. A missing engine tool blocks
        no volume, as ``SyncErrorKind.ENGINE_TOOL_UNAVAILABLE`` blocks the syncs.
        """
        return VolumeStatus(
            slug=slug,
            config=config,
            ssh_endpoint_status=ssh_endpoint_status,
            diagnostics=diagnostics,
            errors=(
                [VolumeErrorKind.SSH_ENDPOINT_INACTIVE]
                if isinstance(config, RemoteVolume) and not ssh_endpoint_status.usable
                else _volume_errors(diagnostics, config)
                if diagnostics is not None
                else []
            ),
        )


def _volume_errors(
    diag: VolumeDiagnostics,
    volume: Volume,
) -> list[VolumeErrorKind]:
    others = _usability_errors(diag, volume)
    match diag.drive:
        case DriveCheck(kind=DriveCheckKind.PROBE_FAILED):
            return [VolumeErrorKind.DRIVE_UNREADABLE, *others]
        case DriveCheck() as drive if check_failed([drive]):
            # The disk is there, and holds something else.
            absent = VolumeErrorKind.DEVICE_NOT_PRESENT
            return [
                VolumeErrorKind.DRIVE_MISMATCH,
                *(error for error in others if error is not absent),
            ]
        case _:
            return others


def _usability_errors(
    diag: VolumeDiagnostics,
    volume: Volume,
) -> list[VolumeErrorKind]:
    match (diag.capabilities, volume.mount):
        case _ if diag.sentinel_unreadable is not None:
            return [VolumeErrorKind.SENTINEL_UNREADABLE]
        case (
            VolumeCapabilities(sentinel_exists=True, mount=MountCapabilities() as caps),
            BaseMountConfig(),
        ) if _is_left_over(caps, volume):
            return [_mount_sentinel_error(caps, volume)]
        case (None | VolumeCapabilities(sentinel_exists=True), _):
            return []
        case (
            VolumeCapabilities(mount=MountCapabilities() as caps),
            BaseMountConfig(),
        ):
            return [_mount_sentinel_error(caps, volume)]
        case _:
            return [VolumeErrorKind.SENTINEL_NOT_FOUND]


def _is_left_over(caps: MountCapabilities, volume: Volume) -> bool:
    """
    Return whether what is mounted is not the disk image or folder of the config.

    Once its drive was pulled out, it can stay mounted. Its sentinel can still be
    read then, though its files cannot be relied on.
    """
    return image_location(volume) is not None and (
        caps.device_present is False
        or caps.mount_failure_reason
        in {MountFailureKind.IMAGE_LEFT_OPEN, MountFailureKind.IMAGE_MISMATCH}
    )


def _mount_sentinel_error(
    mount_caps: MountCapabilities,
    volume: Volume,
) -> VolumeErrorKind:
    """
    Most specific reason a mount-managed volume's sentinel is missing.

    A cause the mount lifecycle recorded (e.g. NOT_AUTHORIZED →
    POLKIT_RULES_MISSING) wins, so troubleshoot points at the real fix.
    A missing fstab entry matters because udisks would then mount at
    /run/media rather than at the declared path. It explains nothing once the
    drive is mounted at the path, which a run fills in when none is declared.
    """
    path = volume.path
    specific = _mount_lifecycle_failure_error(mount_caps)
    match mount_caps:
        case _ if specific is not None:
            return specific
        case MountCapabilities(device_present=False) if image_location(volume):
            return VolumeErrorKind.IMAGE_NOT_FOUND
        case MountCapabilities(device_present=False):
            return VolumeErrorKind.DEVICE_NOT_PRESENT
        case MountCapabilities(mounted=True, effective_path=str() as at) if at == path:
            return VolumeErrorKind.SENTINEL_NOT_FOUND
        case MountCapabilities(has_fstab_entry=False):
            return VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH
        case MountCapabilities(mounted=False):
            return VolumeErrorKind.VOLUME_NOT_MOUNTED
        case _:
            return VolumeErrorKind.SENTINEL_NOT_FOUND


def _mount_lifecycle_failure_error(
    mount_caps: MountCapabilities,
) -> VolumeErrorKind | None:
    """
    Return the error a recorded mount lifecycle failure upgrades to.

    ``None`` when no upgrade is available; the caller falls back to DEVICE_NOT_PRESENT /
    VOLUME_NOT_MOUNTED / SENTINEL_NOT_FOUND.
    """
    match mount_caps.mount_failure_reason:
        case MountFailureKind.DRIVE_NOT_SET_UP:
            return VolumeErrorKind.DRIVE_NOT_SET_UP
        case MountFailureKind.NOT_AUTHORIZED:
            return VolumeErrorKind.POLKIT_RULES_MISSING
        case MountFailureKind.PASSPHRASE_ID_MISSING:
            return VolumeErrorKind.PASSPHRASE_ID_MISSING
        case MountFailureKind.PASSPHRASE_NOT_AVAILABLE:
            return VolumeErrorKind.PASSPHRASE_NOT_AVAILABLE
        case MountFailureKind.MOUNTED_ELSEWHERE:
            return VolumeErrorKind.VOLUME_MOUNTED_ELSEWHERE
        case MountFailureKind.IMAGE_UNREADABLE:
            return VolumeErrorKind.IMAGE_UNREADABLE
        case MountFailureKind.ATTACH_FAILED:
            return VolumeErrorKind.ATTACH_FAILED
        case MountFailureKind.IMAGE_LEFT_OPEN:
            return VolumeErrorKind.IMAGE_LEFT_OPEN
        case MountFailureKind.IMAGE_MISMATCH:
            return VolumeErrorKind.IMAGE_MISMATCH
        case MountFailureKind.VOLUME_UUID_MISSING:
            return VolumeErrorKind.VOLUME_UUID_MISSING
        case MountFailureKind.LOGICAL_VOLUME_NOT_FOUND:
            return VolumeErrorKind.LOGICAL_VOLUME_NOT_FOUND
        case MountFailureKind.PARTITION_NOT_FOUND:
            return VolumeErrorKind.PARTITION_NOT_FOUND
        case MountFailureKind.UNLOCK_FAILED:
            return VolumeErrorKind.UNLOCK_FAILED
        case MountFailureKind.MOUNT_FAILED | MountFailureKind.PROBE_FAILED:
            return VolumeErrorKind.MOUNT_FAILED
        case _:
            return None
