"""Scenarios about mount-managed volumes: udisks, fstab, LUKS, polkit, macOS."""

from nbkp.config import (
    ApfsMountConfig,
    Config,
    CredentialId,
    DiskImageMountConfig,
    DriveConfig,
    FscryptMountConfig,
    GocryptfsMountConfig,
    LocalVolume,
    LuksEncryptionConfig,
    NewVolumeConfig,
    SnapshotsConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    VeraCryptMountConfig,
    VolumeSlug,
)
from nbkp.disks import (
    DriveCheck,
    DriveCheckKind,
    MountFailureKind,
    MountToolCapabilities,
)
from nbkp.mountengine.comparison import CheckOutcome, DriveField, FieldCheck
from nbkp.preflight import (
    DestinationEndpointDiagnostics,
    DestinationEndpointErrorKind,
    LatestSymlinkState,
    MountCapabilities,
    SnapshotDirsDiagnostics,
    SshEndpointStatus,
    SshEndpointToolNeeds,
    StagingDiagnostics,
    SyncStatus,
    VolumeCapabilities,
    VolumeErrorKind,
)
from nbkp.preflight.testkit.common import inactive_dst_ep_status
from nbkp.preflight.testkit.troubleshoot.scenario import (
    BOTH_ENDPOINTS_INACTIVE,
    Scenario,
    ScenarioStatuses,
    SharedStatuses,
    broken_destination,
    sync_from_laptop,
    volume_status,
)
from nbkp.preflight.testkit.troubleshoot.ssh import (
    BTRFS_HOST_TOOLS,
    DISK_IMAGE_NEEDS,
    FSCRYPT_NEEDS,
    GOCRYPTFS_NEEDS,
    GOCRYPTFS_TOOLS,
    MACOS_TOOLS,
    MOUNT_NEEDS,
    UDISKS_TOOLS,
    VERACRYPT_NEEDS,
    localhost_status,
)

# udisks tools healthy: the errors are at the volume level
_LOCALHOST_UDISKS_SSH = localhost_status(mount_tools=UDISKS_TOOLS, needs=MOUNT_NEEDS)


def _encrypted_volume(slug: str, path: str, device_uuid: str) -> LocalVolume:
    """Build a LUKS volume whose passphrase id is its slug without ``mount-``."""
    return LocalVolume(
        slug=slug,
        path=path,
        mount=UdisksMountConfig(
            device_uuid=device_uuid,
            encryption=LuksEncryptionConfig(
                passphrase_id=slug.removeprefix("mount-"),
            ),
        ),
    )


def _mount_caps(
    mount: MountCapabilities,
    *,
    sentinel_exists: bool,
) -> VolumeCapabilities:
    return VolumeCapabilities(
        sentinel_exists=sentinel_exists,
        is_btrfs_filesystem=False,
        hardlink_supported=True,
        reflink_supported=False,
        btrfs_user_subvol_rm=False,
        mount=mount,
    )


def _unmounted_volume_scenario(
    sync_slug: SyncSlug,
    volume: LocalVolume,
    ssh_status: SshEndpointStatus,
    capabilities: VolumeCapabilities,
    error: VolumeErrorKind,
    *,
    drive: DriveCheck | None = None,
) -> Scenario:
    """Build a sync from the inactive laptop to a volume that is not usable."""
    endpoint = SyncEndpointSlug(f"{volume.slug}-dst")

    def statuses(config: Config, shared: SharedStatuses) -> ScenarioStatuses:
        vs = volume_status(
            config,
            volume.slug,
            ssh_status,
            capabilities,
            (error,),
            drive=drive,
        )
        return ScenarioStatuses(
            volumes=(vs,),
            syncs=(
                SyncStatus(
                    slug=sync_slug,
                    config=config.syncs[sync_slug],
                    source_endpoint_status=shared.laptop_src_inactive,
                    destination_endpoint_status=inactive_dst_ep_status(endpoint, vs),
                    errors=list(BOTH_ENDPOINTS_INACTIVE),
                ),
            ),
        )

    return Scenario(
        statuses=statuses,
        volumes=(volume,),
        sync_endpoints=(SyncEndpoint(slug=endpoint, volume=volume.slug),),
        syncs=(sync_from_laptop(sync_slug, endpoint),),
    )


# In the mount-encrypted and mount-device-missing scenarios the SSH endpoint
# has mount tool errors (inactive) but the volume errors are kept for the
# demo; in production, from_diagnostics() would short-circuit the volume to
# SSH_ENDPOINT_INACTIVE only.

# udisksctl missing: the volume probe shows the device present but not
# unlocked/mounted (VOLUME_NOT_MOUNTED).
MOUNT_ENCRYPTED = _unmounted_volume_scenario(
    SyncSlug("mount-encrypted-errors"),
    _encrypted_volume(
        "mount-encrypted",
        "/mnt/encrypted",
        "5941f273-f73c-44c5-a3ef-fae7248db1b6",
    ),
    localhost_status(
        mount_tools=MountToolCapabilities(
            has_udisksctl=False,
            has_findmnt=True,
            has_lsblk=True,
        ),
        needs=MOUNT_NEEDS,
    ),
    _mount_caps(
        MountCapabilities(
            has_fstab_entry=True,
            fstab_target="/mnt/encrypted",
            device_present=True,
            unlocked=False,
            mounted=False,
        ),
        sentinel_exists=True,
    ),
    VolumeErrorKind.VOLUME_NOT_MOUNTED,
)

# Device present but not mounted (VOLUME_NOT_MOUNTED).
MOUNT_UNENCRYPTED = _unmounted_volume_scenario(
    SyncSlug("mount-unencrypted-errors"),
    LocalVolume(
        slug="mount-unencrypted",
        path="/mnt/usb-backup",
        mount=UdisksMountConfig(device_uuid="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"),
    ),
    _LOCALHOST_UDISKS_SSH,
    _mount_caps(
        MountCapabilities(
            has_fstab_entry=True,
            fstab_target="/mnt/usb-backup",
            device_present=True,
            mounted=False,
        ),
        sentinel_exists=True,
    ),
    VolumeErrorKind.VOLUME_NOT_MOUNTED,
)

# localhost: btrfs + udisks all present
_LOCALHOST_BTRFS_SUBVOLRM_SSH = localhost_status(
    host_tools=BTRFS_HOST_TOOLS,
    mount_tools=UDISKS_TOOLS.model_copy(update={"has_btrfs_module": True}),
    needs=SshEndpointToolNeeds(
        mount_engines=frozenset({"udisks"}),
        has_btrfs_mount=True,
        snapshot_engines=frozenset({"btrfs"}),
    ),
)


def _btrfs_subvolrm_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # The encrypted btrfs volume unlocks and mounts fine, but the live mount
    # lacks user_subvol_rm_allowed (needed for snapshot pruning).  The volume
    # itself is healthy; the missing option is a destination-endpoint error,
    # whose fix covers the udisks-managed branch (fstab + mount_options.conf).
    vs = volume_status(
        config,
        VolumeSlug("mount-btrfs-subvolrm"),
        _LOCALHOST_BTRFS_SUBVOLRM_SSH,
        VolumeCapabilities(
            sentinel_exists=True,
            is_btrfs_filesystem=True,
            hardlink_supported=True,
            reflink_supported=False,
            btrfs_user_subvol_rm=False,
            mount=MountCapabilities(
                has_fstab_entry=True,
                fstab_target="/mnt/btrfs-subvolrm",
                device_present=True,
                unlocked=True,
                mounted=True,
            ),
        ),
    )
    return ScenarioStatuses(
        volumes=(vs,),
        syncs=(
            broken_destination(
                config,
                shared,
                SyncSlug("mount-btrfs-subvolrm-missing"),
                vs,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("mount-btrfs-subvolrm-dst"),
                    sentinel_exists=True,
                    endpoint_writable=True,
                    staging=StagingDiagnostics(
                        exists=True,
                        is_subvolume=True,
                        writable=True,
                    ),
                    snapshot_dirs=SnapshotDirsDiagnostics(exists=True, writable=True),
                    latest=LatestSymlinkState(exists=True, raw_target="/dev/null"),
                ),
                errors=[DestinationEndpointErrorKind.VOL_NOT_MOUNTED_USER_SUBVOL_RM],
            ),
        ),
    )


MOUNT_BTRFS_SUBVOLRM = Scenario(
    statuses=_btrfs_subvolrm_statuses,
    volumes=(
        _encrypted_volume(
            "mount-btrfs-subvolrm",
            "/mnt/btrfs-subvolrm",
            "99999999-aaaa-bbbb-cccc-dddddddddddd",
        ),
    ),
    sync_endpoints=(
        SyncEndpoint(
            slug="mount-btrfs-subvolrm-dst",
            volume="mount-btrfs-subvolrm",
            snapshots=SnapshotsConfig(engine="btrfs"),
        ),
    ),
    syncs=(
        sync_from_laptop("mount-btrfs-subvolrm-missing", "mount-btrfs-subvolrm-dst"),
    ),
)

# Device not plugged in (DEVICE_NOT_PRESENT), and udisksd not running.
MOUNT_DEVICE_MISSING = _unmounted_volume_scenario(
    SyncSlug("mount-device-missing"),
    _encrypted_volume(
        "mount-device-missing",
        "/mnt/device-missing",
        "dddddddd-eeee-ffff-0000-111111111111",
    ),
    localhost_status(
        mount_tools=UDISKS_TOOLS.model_copy(update={"udisksd_running": False}),
        needs=MOUNT_NEEDS,
    ),
    _mount_caps(
        MountCapabilities(device_present=False, unlocked=None, mounted=None),
        sentinel_exists=False,
    ),
    VolumeErrorKind.DEVICE_NOT_PRESENT,
)

_NOT_SET_UP = SyncSlug("mount-not-set-up")

# Described, but neither created nor detected yet (DRIVE_NOT_SET_UP).
MOUNT_NOT_SET_UP = _unmounted_volume_scenario(
    _NOT_SET_UP,
    LocalVolume(
        slug=_NOT_SET_UP,
        mount=UdisksMountConfig(
            encryption=LuksEncryptionConfig(passphrase_id=_NOT_SET_UP),
            drive=DriveConfig(disk="/dev/disk/by-id/usb-WD_Elements_2620_575833-0:0"),
        ),
    ),
    _LOCALHOST_UDISKS_SSH,
    _mount_caps(
        MountCapabilities(
            device_present=False,
            mount_failure_reason=MountFailureKind.DRIVE_NOT_SET_UP,
        ),
        sentinel_exists=False,
    ),
    VolumeErrorKind.DRIVE_NOT_SET_UP,
)

_MISMATCH_UUID = "cccccccc-dddd-eeee-ffff-000000000000"

# Mounted, with another label than in the config (DRIVE_MISMATCH).
MOUNT_DRIVE_MISMATCH = _unmounted_volume_scenario(
    SyncSlug("mount-drive-mismatch"),
    LocalVolume(
        slug="mount-drive-mismatch",
        mount=UdisksMountConfig(
            device_uuid=_MISMATCH_UUID,
            drive=DriveConfig(filesystem="ext4", filesystem_label="photos"),
        ),
    ),
    _LOCALHOST_UDISKS_SSH,
    _mount_caps(
        MountCapabilities(device_present=True, mounted=True),
        sentinel_exists=True,
    ),
    VolumeErrorKind.DRIVE_MISMATCH,
    drive=DriveCheck(
        VolumeSlug("mount-drive-mismatch"),
        DriveCheckKind.CHECKED,
        (
            FieldCheck(DriveField.DEVICE_UUID, CheckOutcome.OK, _MISMATCH_UUID),
            FieldCheck(DriveField.FILESYSTEM, CheckOutcome.MISMATCH, "ext4", "xfs"),
            FieldCheck(
                DriveField.FILESYSTEM_LABEL,
                CheckOutcome.MISMATCH,
                "photos",
                "videos",
            ),
        ),
    ),
)

# lsblk fails, so nothing says what the drive is (DRIVE_UNREADABLE).
MOUNT_DRIVE_UNREADABLE = _unmounted_volume_scenario(
    SyncSlug("mount-drive-unreadable"),
    LocalVolume(
        slug="mount-drive-unreadable",
        mount=UdisksMountConfig(device_uuid=_MISMATCH_UUID),
    ),
    _LOCALHOST_UDISKS_SSH,
    _mount_caps(
        MountCapabilities(device_present=True, mounted=True),
        sentinel_exists=True,
    ),
    VolumeErrorKind.DRIVE_UNREADABLE,
    drive=DriveCheck(
        VolumeSlug("mount-drive-unreadable"),
        DriveCheckKind.PROBE_FAILED,
        detail="lsblk failed (exit 1): lsblk: failed to access sysfs directory",
    ),
)

# Device present, but no fstab entry maps it to the configured path, so
# udisks would mount it under /run/media instead (FSTAB_MOUNTPOINT_MISMATCH).
MOUNT_FSTAB_MISMATCH = _unmounted_volume_scenario(
    SyncSlug("mount-fstab-mismatch"),
    _encrypted_volume(
        "mount-fstab-mismatch",
        "/mnt/fstab-mismatch",
        "11111111-2222-3333-4444-555555555555",
    ),
    _LOCALHOST_UDISKS_SSH,
    _mount_caps(
        MountCapabilities(
            has_fstab_entry=False,
            device_present=True,
            unlocked=True,
            mounted=False,
        ),
        sentinel_exists=False,
    ),
    VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH,
)


def _failed_mount_caps(path: str, reason: MountFailureKind) -> VolumeCapabilities:
    """
    Return mount capabilities whose lifecycle reported *reason*.

    Preflight surfaces *reason* instead of VOLUME_NOT_MOUNTED.
    """
    return _mount_caps(
        MountCapabilities(
            has_fstab_entry=True,
            fstab_target=path,
            device_present=True,
            unlocked=reason == MountFailureKind.MOUNT_FAILED,
            mounted=False,
            mount_failure_reason=reason,
        ),
        sentinel_exists=False,
    )


MOUNT_LUKS_FAILED = _unmounted_volume_scenario(
    SyncSlug("mount-luks-failed"),
    _encrypted_volume(
        "mount-luks-failed",
        "/mnt/luks-failed",
        "66666666-7777-8888-9999-aaaaaaaaaaaa",
    ),
    _LOCALHOST_UDISKS_SSH,
    _failed_mount_caps("/mnt/luks-failed", MountFailureKind.UNLOCK_FAILED),
    VolumeErrorKind.UNLOCK_FAILED,
)

# Unlocked, but the mount step failed.
MOUNT_MOUNT_FAILED = _unmounted_volume_scenario(
    SyncSlug("mount-mount-failed"),
    _encrypted_volume(
        "mount-mount-failed",
        "/mnt/mount-failed",
        "77777777-8888-9999-aaaa-bbbbbbbbbbbb",
    ),
    _LOCALHOST_UDISKS_SSH,
    _failed_mount_caps("/mnt/mount-failed", MountFailureKind.MOUNT_FAILED),
    VolumeErrorKind.MOUNT_FAILED,
)

# udisks refused the action under --no-user-interaction because no polkit
# rule allows it.  The host also lacks the udisks btrfs module
# (SshEndpointWarningKind.UDISKS_BTRFS_MODULE_MISSING — a warning, not an error).
MOUNT_POLKIT_REFUSED = _unmounted_volume_scenario(
    SyncSlug("mount-polkit-refused"),
    _encrypted_volume(
        "mount-polkit-refused",
        "/mnt/polkit-refused",
        "88888888-9999-aaaa-bbbb-cccccccccccc",
    ),
    localhost_status(
        host_tools=BTRFS_HOST_TOOLS,
        mount_tools=UDISKS_TOOLS.model_copy(update={"has_btrfs_module": False}),
        needs=SshEndpointToolNeeds(
            mount_engines=frozenset({"udisks"}),
            has_btrfs_mount=True,
        ),
    ),
    _failed_mount_caps("/mnt/polkit-refused", MountFailureKind.NOT_AUTHORIZED),
    VolumeErrorKind.POLKIT_RULES_MISSING,
)


def _loop_image_volume(slug: str) -> LocalVolume:
    """Build a LUKS volume in a disk image of a Linux host."""
    name = slug.removeprefix("mount-")
    return LocalVolume(
        slug=slug,
        path=f"/mnt/{name}",
        mount=UdisksMountConfig(
            device_uuid="22222222-3333-4444-5555-666666666666",
            image=f"/srv/images/{name}.img",
            encryption=LuksEncryptionConfig(passphrase_id=name),
        ),
    )


# udisks could not give the disk image a loop device.
MOUNT_ATTACH_FAILED = _unmounted_volume_scenario(
    SyncSlug("mount-attach-failed"),
    _loop_image_volume("mount-attach-failed"),
    _LOCALHOST_UDISKS_SSH,
    _failed_mount_caps("/mnt/attach-failed", MountFailureKind.ATTACH_FAILED),
    VolumeErrorKind.ATTACH_FAILED,
)

# The image is in the home directory of another user.
MOUNT_IMAGE_UNREADABLE = _unmounted_volume_scenario(
    SyncSlug("mount-image-unreadable"),
    _loop_image_volume("mount-image-unreadable"),
    _LOCALHOST_UDISKS_SSH,
    _mount_caps(
        MountCapabilities(mount_failure_reason=MountFailureKind.IMAGE_UNREADABLE),
        sentinel_exists=False,
    ),
    VolumeErrorKind.IMAGE_UNREADABLE,
)

# The volume it was on is mounted, but the file is gone.
MOUNT_IMAGE_GONE = _unmounted_volume_scenario(
    SyncSlug("mount-image-gone"),
    _loop_image_volume("mount-image-gone"),
    _LOCALHOST_UDISKS_SSH,
    _mount_caps(
        MountCapabilities(device_present=False, mounted=False),
        sentinel_exists=False,
    ),
    VolumeErrorKind.IMAGE_NOT_ON_VOLUME,
)

# Its drive was pulled out while it was attached, and plugged in again.
MOUNT_IMAGE_LEFT_OPEN = _unmounted_volume_scenario(
    SyncSlug("mount-image-left-open"),
    _loop_image_volume("mount-image-left-open"),
    _LOCALHOST_UDISKS_SSH,
    _failed_mount_caps("/mnt/image-left-open", MountFailureKind.IMAGE_LEFT_OPEN),
    VolumeErrorKind.IMAGE_LEFT_OPEN,
)

# The configured UUID is not the one of what the disk image holds.
MOUNT_IMAGE_MISMATCH = _unmounted_volume_scenario(
    SyncSlug("mount-image-mismatch"),
    _loop_image_volume("mount-image-mismatch"),
    _LOCALHOST_UDISKS_SSH,
    _failed_mount_caps("/mnt/image-mismatch", MountFailureKind.IMAGE_MISMATCH),
    VolumeErrorKind.IMAGE_MISMATCH,
)


def _lvm_volume(slug: str) -> LocalVolume:
    """Build a volume that is an LVM logical volume in a LUKS container."""
    return LocalVolume(
        slug=slug,
        mount=UdisksMountConfig(
            device_uuid="33333333-4444-5555-6666-777777777777",
            encryption=LuksEncryptionConfig(passphrase_id="lvm"),  # noqa: S106 -- an id
            logical_volume="backups/photos",
        ),
    )


# udisks lacks the module without which it could not lock the container again.
LVM_MODULE_MISSING = _unmounted_volume_scenario(
    SyncSlug("lvm-module-missing"),
    _lvm_volume("lvm-module-missing"),
    localhost_status(
        mount_tools=UDISKS_TOOLS.model_copy(update={"has_lvm_module": False}),
        needs=SshEndpointToolNeeds(
            mount_engines=frozenset({"udisks"}),
            has_lvm_mount=True,
        ),
    ),
    _mount_caps(
        MountCapabilities(device_present=True, unlocked=False, mounted=False),
        sentinel_exists=False,
    ),
    VolumeErrorKind.VOLUME_NOT_MOUNTED,
)

# The container was unlocked, but the logical volume is not in it.
LVM_VOLUME_NOT_FOUND = _unmounted_volume_scenario(
    SyncSlug("lvm-volume-not-found"),
    _lvm_volume("lvm-volume-not-found"),
    _LOCALHOST_UDISKS_SSH,
    _failed_mount_caps(
        "/run/media/user/photos",
        MountFailureKind.LOGICAL_VOLUME_NOT_FOUND,
    ),
    VolumeErrorKind.LOGICAL_VOLUME_NOT_FOUND,
)


def _inner_partition_volume(slug: str) -> LocalVolume:
    """Build a volume that is a partition inside a LUKS container."""
    return LocalVolume(
        slug=slug,
        mount=UdisksMountConfig(
            device_uuid="33333333-4444-5555-6666-777777777777",
            encryption=LuksEncryptionConfig(passphrase_id="disk"),  # noqa: S106 -- an id
            volume_uuid="44444444-5555-6666-7777-888888888888",
        ),
    )


# Nothing on the host can hand the unlocked device back to udisks.
INNER_PARTITION_NO_PYTHON = _unmounted_volume_scenario(
    SyncSlug("inner-partition-no-python"),
    _inner_partition_volume("inner-partition-no-python"),
    localhost_status(
        mount_tools=UDISKS_TOOLS.model_copy(update={"has_python": False}),
        needs=SshEndpointToolNeeds(
            mount_engines=frozenset({"udisks"}),
            has_inner_partition=True,
        ),
    ),
    _mount_caps(
        MountCapabilities(device_present=True, unlocked=False, mounted=False),
        sentinel_exists=False,
    ),
    VolumeErrorKind.VOLUME_NOT_MOUNTED,
)

# The container was unlocked, but no partition in it has the UUID.
INNER_PARTITION_NOT_FOUND = _unmounted_volume_scenario(
    SyncSlug("inner-partition-not-found"),
    _inner_partition_volume("inner-partition-not-found"),
    _LOCALHOST_UDISKS_SSH,
    _failed_mount_caps(
        "/run/media/user/docs",
        MountFailureKind.PARTITION_NOT_FOUND,
    ),
    VolumeErrorKind.PARTITION_NOT_FOUND,
)

# Drive plugged in, but its passphrase cannot be retrieved.
MOUNT_NO_PASSPHRASE = _unmounted_volume_scenario(
    SyncSlug("mount-no-passphrase"),
    _encrypted_volume(
        "mount-no-passphrase",
        "/mnt/no-passphrase",
        "bbbbbbbb-cccc-dddd-eeee-ffffffffffff",
    ),
    _LOCALHOST_UDISKS_SSH,
    _failed_mount_caps("/mnt/no-passphrase", MountFailureKind.PASSPHRASE_NOT_AVAILABLE),
    VolumeErrorKind.PASSPHRASE_NOT_AVAILABLE,
)

# A Mac recent enough for the macOS engines: the errors are at the volume level.
_LOCALHOST_MACOS_SSH = localhost_status(
    mount_tools=MACOS_TOOLS,
    needs=DISK_IMAGE_NEEDS,
)


def _disk_image_volume(slug: str) -> LocalVolume:
    name = slug.removeprefix("image-")
    return LocalVolume(
        slug=slug,
        path=f"/Volumes/{name}",
        mount=DiskImageMountConfig(
            image=f"/Users/user/Images/{name}.dmg",
            passphrase_id=name,
        ),
    )


# The apfs or disk-image engine on a host that is no Mac (DISKUTIL_NOT_FOUND).
IMAGE_NOT_MACOS = _unmounted_volume_scenario(
    SyncSlug("image-not-macos"),
    _disk_image_volume("image-not-macos"),
    localhost_status(
        mount_tools=MountToolCapabilities(has_diskutil=False),
        needs=DISK_IMAGE_NEEDS,
    ),
    _mount_caps(MountCapabilities(), sentinel_exists=False),
    VolumeErrorKind.SENTINEL_NOT_FOUND,
)

# A macOS whose diskutil cannot attach images (MACOS_TOO_OLD), and no image.
IMAGE_OLD_MACOS = _unmounted_volume_scenario(
    SyncSlug("image-old-macos"),
    _disk_image_volume("image-old-macos"),
    localhost_status(
        mount_tools=MountToolCapabilities(
            has_diskutil=True,
            macos_version="15.7",
            macos_supported=False,
        ),
        needs=DISK_IMAGE_NEEDS,
    ),
    _mount_caps(
        MountCapabilities(device_present=False, mounted=False),
        sentinel_exists=False,
    ),
    VolumeErrorKind.IMAGE_NOT_FOUND,
)

# Another volume had the name first, so macOS mounted this one beside it.
IMAGE_MOUNTED_ELSEWHERE = _unmounted_volume_scenario(
    SyncSlug("image-elsewhere"),
    _disk_image_volume("image-elsewhere"),
    _LOCALHOST_MACOS_SSH,
    _mount_caps(
        MountCapabilities(
            device_present=True,
            unlocked=True,
            mounted=True,
            effective_path="/Volumes/elsewhere 1",
            mount_failure_reason=MountFailureKind.MOUNTED_ELSEWHERE,
        ),
        sentinel_exists=False,
    ),
    VolumeErrorKind.VOLUME_MOUNTED_ELSEWHERE,
)

IMAGE_UNLOCK_FAILED = _unmounted_volume_scenario(
    SyncSlug("image-unlock-failed"),
    _disk_image_volume("image-unlock-failed"),
    _LOCALHOST_MACOS_SSH,
    _failed_mount_caps("/Volumes/unlock-failed", MountFailureKind.UNLOCK_FAILED),
    VolumeErrorKind.UNLOCK_FAILED,
)

# An unencrypted image that is damaged: attached in a step of its own.
IMAGE_ATTACH_FAILED = _unmounted_volume_scenario(
    SyncSlug("image-attach-failed"),
    LocalVolume(
        slug="image-attach-failed",
        mount=DiskImageMountConfig(image="/Users/user/Images/plain.dmg"),
    ),
    _LOCALHOST_MACOS_SSH,
    _failed_mount_caps("/Volumes/plain", MountFailureKind.ATTACH_FAILED),
    VolumeErrorKind.ATTACH_FAILED,
)


def _shared_image(
    slug: str,
    volume_uuid: str | None = None,
    volume_passphrase_id: CredentialId | None = None,
) -> LocalVolume:
    return LocalVolume(
        slug=slug,
        mount=DiskImageMountConfig(
            image=f"/Users/user/Images/{slug}.dmg",
            volume_uuid=volume_uuid,
            volume_passphrase_id=volume_passphrase_id,
        ),
    )


# An image with several partitions, and a config that does not say which.
IMAGE_VOLUME_UUID_MISSING = _unmounted_volume_scenario(
    SyncSlug("image-no-volume-uuid"),
    _shared_image("image-no-volume-uuid"),
    _LOCALHOST_MACOS_SSH,
    _failed_mount_caps("/Volumes/several", MountFailureKind.VOLUME_UUID_MISSING),
    VolumeErrorKind.VOLUME_UUID_MISSING,
)

IMAGE_VOLUME_MISMATCH = _unmounted_volume_scenario(
    SyncSlug("image-volume-mismatch"),
    _shared_image(
        "image-volume-mismatch",
        volume_uuid="cccccccc-dddd-eeee-ffff-222222222222",
    ),
    _LOCALHOST_MACOS_SSH,
    _failed_mount_caps("/Volumes/mismatch", MountFailureKind.IMAGE_MISMATCH),
    VolumeErrorKind.IMAGE_MISMATCH,
)

# The image was attached, but not the encrypted volume in it unlocked.
IMAGE_VOLUME_UNLOCK_FAILED = _unmounted_volume_scenario(
    SyncSlug("image-volume-unlock-failed"),
    _shared_image(
        "image-volume-unlock-failed",
        volume_passphrase_id=CredentialId("inner"),
    ),
    _LOCALHOST_MACOS_SSH,
    _mount_caps(
        MountCapabilities(
            device_present=True,
            attached=True,
            unlocked=False,
            mounted=False,
            mount_failure_reason=MountFailureKind.UNLOCK_FAILED,
        ),
        sentinel_exists=False,
    ),
    VolumeErrorKind.UNLOCK_FAILED,
)

# Described for `disks create-script`, which has not created it yet.
APFS_NOT_SET_UP = _unmounted_volume_scenario(
    SyncSlug("apfs-not-set-up"),
    LocalVolume(
        slug="apfs-not-set-up",
        mount=ApfsMountConfig(drive=NewVolumeConfig()),
    ),
    _LOCALHOST_MACOS_SSH,
    _mount_caps(
        MountCapabilities(
            device_present=False,
            mount_failure_reason=MountFailureKind.DRIVE_NOT_SET_UP,
        ),
        sentinel_exists=False,
    ),
    VolumeErrorKind.DRIVE_NOT_SET_UP,
)

# Encrypted, although its config names no passphrase.
APFS_PASSPHRASE_ID_MISSING = _unmounted_volume_scenario(
    SyncSlug("apfs-no-passphrase-id"),
    LocalVolume(
        slug="apfs-no-passphrase-id",
        mount=ApfsMountConfig(volume_uuid="cccccccc-dddd-eeee-ffff-111111111111"),
    ),
    _LOCALHOST_MACOS_SSH,
    _failed_mount_caps("/Volumes/locked", MountFailureKind.PASSPHRASE_ID_MISSING),
    VolumeErrorKind.PASSPHRASE_ID_MISSING,
)

APFS_MOUNT_FAILED = _unmounted_volume_scenario(
    SyncSlug("apfs-mount-failed"),
    LocalVolume(
        slug="apfs-mount-failed",
        mount=ApfsMountConfig(
            volume_uuid="cccccccc-dddd-eeee-ffff-000000000000",
            passphrase_id="apfs",  # noqa: S106 -- an id, not a passphrase
        ),
    ),
    _LOCALHOST_MACOS_SSH,
    _failed_mount_caps("/Volumes/apfs", MountFailureKind.MOUNT_FAILED),
    VolumeErrorKind.MOUNT_FAILED,
)


def _veracrypt_drive(slug: str) -> LocalVolume:
    return LocalVolume(
        slug=slug,
        mount=UdisksMountConfig(
            partition_uuid="f24013df-0001-4000-8000-000000000001",
            encryption=VeraCryptEncryptionConfig(
                passphrase_id="veracrypt",  # noqa: S106 -- an id, not a passphrase
                pim=600,
            ),
        ),
    )


# udisks was not told to unlock VeraCrypt volumes, and nothing can ask it to.
VERACRYPT_NOT_SET_UP = _unmounted_volume_scenario(
    SyncSlug("veracrypt-not-set-up"),
    _veracrypt_drive("veracrypt-not-set-up"),
    localhost_status(
        mount_tools=UDISKS_TOOLS.model_copy(
            update={"has_stdio_bridge": False, "tcrypt_enabled": False},
        ),
        needs=SshEndpointToolNeeds(
            mount_engines=frozenset({"udisks"}),
            has_veracrypt_mount=True,
        ),
    ),
    _mount_caps(
        MountCapabilities(device_present=True, unlocked=False, mounted=False),
        sentinel_exists=False,
    ),
    VolumeErrorKind.VOLUME_NOT_MOUNTED,
)

VERACRYPT_UNLOCK_FAILED = _unmounted_volume_scenario(
    SyncSlug("veracrypt-unlock-failed"),
    _veracrypt_drive("veracrypt-unlock-failed"),
    _LOCALHOST_UDISKS_SSH,
    _mount_caps(
        MountCapabilities(
            device_present=True,
            unlocked=False,
            mounted=False,
            mount_failure_reason=MountFailureKind.UNLOCK_FAILED,
        ),
        sentinel_exists=False,
    ),
    VolumeErrorKind.UNLOCK_FAILED,
)


def _veracrypt_image(slug: str) -> LocalVolume:
    return LocalVolume(
        slug=slug,
        mount=VeraCryptMountConfig(
            image=f"/Users/user/Images/{slug}.hc",
            passphrase_id="veracrypt",  # noqa: S106 -- an id, not a passphrase
            pim=600,
        ),
    )


# A Mac without VeraCrypt (VERACRYPT_NOT_FOUND).
VERACRYPT_MISSING = _unmounted_volume_scenario(
    SyncSlug("veracrypt-missing"),
    _veracrypt_image("veracrypt-missing"),
    localhost_status(
        mount_tools=MACOS_TOOLS.model_copy(update={"has_veracrypt": False}),
        needs=VERACRYPT_NEEDS,
    ),
    _mount_caps(MountCapabilities(), sentinel_exists=False),
    VolumeErrorKind.SENTINEL_NOT_FOUND,
)

# The build for macFUSE, of an old version.
VERACRYPT_UNSUPPORTED = _unmounted_volume_scenario(
    SyncSlug("veracrypt-unsupported"),
    _veracrypt_image("veracrypt-unsupported"),
    localhost_status(
        mount_tools=MACOS_TOOLS.model_copy(
            update={
                "has_veracrypt": True,
                "veracrypt_uses_fuse_t": False,
                "veracrypt_version": "1.26.7",
                "veracrypt_supported": False,
            },
        ),
        needs=VERACRYPT_NEEDS,
    ),
    _failed_mount_caps("/Volumes/photos", MountFailureKind.MOUNT_FAILED),
    VolumeErrorKind.MOUNT_FAILED,
)

VERACRYPT_IMAGE_UNLOCK_FAILED = _unmounted_volume_scenario(
    SyncSlug("veracrypt-image-unlock-failed"),
    _veracrypt_image("veracrypt-image-unlock-failed"),
    localhost_status(mount_tools=MACOS_TOOLS, needs=VERACRYPT_NEEDS),
    _failed_mount_caps("/Volumes/photos", MountFailureKind.UNLOCK_FAILED),
    VolumeErrorKind.UNLOCK_FAILED,
)


def _gocryptfs_folder(slug: str) -> LocalVolume:
    return LocalVolume(
        slug=slug,
        path=f"/mnt/{slug}",
        mount=GocryptfsMountConfig(
            encrypted_dir=f"/srv/{slug}.encrypted",
            passphrase_id="gocryptfs",  # noqa: S106 -- an id, not a passphrase
        ),
    )


# Neither gocryptfs nor what closes its folders is installed.
GOCRYPTFS_MISSING = _unmounted_volume_scenario(
    SyncSlug("gocryptfs-missing"),
    _gocryptfs_folder("gocryptfs-missing"),
    localhost_status(
        mount_tools=MountToolCapabilities(
            has_gocryptfs=False,
            has_fusermount=False,
            has_findmnt=True,
        ),
        needs=GOCRYPTFS_NEEDS,
    ),
    _mount_caps(MountCapabilities(), sentinel_exists=False),
    VolumeErrorKind.SENTINEL_NOT_FOUND,
)

GOCRYPTFS_FOLDER_NOT_FOUND = _unmounted_volume_scenario(
    SyncSlug("gocryptfs-not-found"),
    _gocryptfs_folder("gocryptfs-not-found"),
    localhost_status(mount_tools=GOCRYPTFS_TOOLS, needs=GOCRYPTFS_NEEDS),
    _mount_caps(MountCapabilities(device_present=False), sentinel_exists=False),
    VolumeErrorKind.IMAGE_NOT_FOUND,
)

GOCRYPTFS_MOUNT_FAILED = _unmounted_volume_scenario(
    SyncSlug("gocryptfs-mount-failed"),
    _gocryptfs_folder("gocryptfs-mount-failed"),
    localhost_status(mount_tools=GOCRYPTFS_TOOLS, needs=GOCRYPTFS_NEEDS),
    _failed_mount_caps("/mnt/gocryptfs-mount-failed", MountFailureKind.MOUNT_FAILED),
    VolumeErrorKind.MOUNT_FAILED,
)


def _fscrypt_folder(slug: str) -> LocalVolume:
    return LocalVolume(
        slug=slug,
        path=f"/srv/{slug}",
        mount=FscryptMountConfig(
            passphrase_id="fscrypt",  # noqa: S106 -- an id, not a passphrase
        ),
    )


FSCRYPT_MISSING = _unmounted_volume_scenario(
    SyncSlug("fscrypt-missing"),
    _fscrypt_folder("fscrypt-missing"),
    localhost_status(
        mount_tools=MountToolCapabilities(has_fscrypt=False),
        needs=FSCRYPT_NEEDS,
    ),
    _mount_caps(MountCapabilities(), sentinel_exists=False),
    VolumeErrorKind.SENTINEL_NOT_FOUND,
)

# Installed, and never set up.
FSCRYPT_NOT_SET_UP = _unmounted_volume_scenario(
    SyncSlug("fscrypt-not-set-up"),
    _fscrypt_folder("fscrypt-not-set-up"),
    localhost_status(
        mount_tools=MountToolCapabilities(has_fscrypt=True, fscrypt_set_up=False),
        needs=FSCRYPT_NEEDS,
    ),
    _mount_caps(MountCapabilities(), sentinel_exists=False),
    VolumeErrorKind.SENTINEL_NOT_FOUND,
)

FSCRYPT_MOUNT_FAILED = _unmounted_volume_scenario(
    SyncSlug("fscrypt-mount-failed"),
    _fscrypt_folder("fscrypt-mount-failed"),
    localhost_status(
        mount_tools=MountToolCapabilities(has_fscrypt=True, fscrypt_set_up=True),
        needs=FSCRYPT_NEEDS,
    ),
    _failed_mount_caps("/srv/fscrypt-mount-failed", MountFailureKind.MOUNT_FAILED),
    VolumeErrorKind.MOUNT_FAILED,
)
