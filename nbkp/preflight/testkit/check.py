"""Fake ``preflight check`` data."""

from nbkp.config import (
    Config,
    LocalVolume,
    LuksEncryptionConfig,
    RsyncSyncConfig,
    SshEndpoint,
    SshEndpointSlug,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    UdisksMountConfig,
    VolumeSlug,
)
from nbkp.config.testkit import (
    base_ssh_endpoints,
    base_sync_endpoints,
    base_syncs,
    base_volumes,
)
from nbkp.fsprotocol import Snapshot
from nbkp.preflight import (
    DestinationEndpointDiagnostics,
    LatestSymlinkState,
    MountCapabilities,
    SnapshotDirsDiagnostics,
    SshEndpointDiagnostics,
    SshEndpointStatus,
    StagingDiagnostics,
    SyncErrorKind,
    SyncStatus,
    VolumeCapabilities,
    VolumeDiagnostics,
    VolumeErrorKind,
    VolumeStatus,
)
from nbkp.preflight.status.result import PreflightResult
from nbkp.preflight.testkit.common import (
    LOCALHOST_SSH_STATUS,
    LOCALHOST_SSH_STATUS_BTRFS,
    SENTINEL_MISSING_CAPS,
    active_dst_ep_status,
    active_src_ep_status,
    assemble_preflight_result,
    collect_ssh_endpoint_statuses,
    inactive_dst_ep_status,
    inactive_src_ep_status,
    standalone_ssh_status,
)


def check_config() -> Config:
    """
    Config with local + remote volumes and varied syncs.

    Includes orphan items to exercise the orphan-config warnings:
    - SSH endpoint ``orphan-server`` (not referenced by any volume)
    - Volume ``orphan-volume`` (not referenced by any sync endpoint)
    - Sync endpoint ``orphan-sync-endpoint`` (not referenced by any sync)
    """
    ssh_endpoints = {
        **base_ssh_endpoints(),
        "orphan-server": SshEndpoint(
            slug="orphan-server",
            host="old.example.com",
            user="backup",
        ),
    }
    volumes = {
        **base_volumes(),
        "external-drive": LocalVolume(slug="external-drive", path="/mnt/external"),
        "orphan-volume": LocalVolume(slug="orphan-volume", path="/mnt/archive"),
        "mount-encrypted": LocalVolume(
            slug="mount-encrypted",
            path="/mnt/encrypted",
            mount=UdisksMountConfig(
                device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
                encryption=LuksEncryptionConfig(
                    passphrase_id="encrypted",  # noqa: S106 -- an id naming the secret, not the secret
                ),
            ),
        ),
        "mount-unencrypted": LocalVolume(
            slug="mount-unencrypted",
            path="/mnt/usb-backup-mount",
            mount=UdisksMountConfig(
                device_uuid="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            ),
        ),
    }
    sync_endpoints = {
        **base_sync_endpoints(),
        "external-root": SyncEndpoint(
            slug="external-root",
            volume="external-drive",
        ),
        "orphan-sync-endpoint": SyncEndpoint(
            slug="orphan-sync-endpoint",
            volume="usb-drive",
            # Distinct subdir so it doesn't overlap usb-photos/usb-music (a root
            # endpoint would be nested over every subdir endpoint on usb-drive).
            # Its demo role is being orphaned (unreferenced by any sync), which a
            # subdir does not change.
            subdir="orphan-data",
        ),
        "mount-encrypted-dst": SyncEndpoint(
            slug="mount-encrypted-dst",
            volume="mount-encrypted",
        ),
        "mount-unencrypted-dst": SyncEndpoint(
            slug="mount-unencrypted-dst",
            volume="mount-unencrypted",
        ),
    }
    syncs = {
        **base_syncs(),
        "disabled-backup": RsyncSyncConfig(
            slug="disabled-backup",
            source="laptop-root",
            destination="external-root",
            enabled=False,
        ),
        "backup-to-encrypted": RsyncSyncConfig(
            slug="backup-to-encrypted",
            source="laptop-root",
            destination="mount-encrypted-dst",
        ),
        "backup-to-unencrypted": RsyncSyncConfig(
            slug="backup-to-unencrypted",
            source="laptop-root",
            destination="mount-unencrypted-dst",
        ),
    }
    return Config(
        ssh_endpoints=ssh_endpoints,
        volumes=volumes,
        sync_endpoints=sync_endpoints,
        syncs=syncs,
    )


def check_data(
    config: Config,
) -> PreflightResult:
    """Volume and sync statuses with mixed active/inactive."""
    _local_caps = VolumeCapabilities(
        sentinel_exists=True,
        is_btrfs_filesystem=False,
        hardlink_supported=True,
        reflink_supported=False,
        btrfs_user_subvol_rm=False,
    )
    _usb_caps = VolumeCapabilities(
        sentinel_exists=True,
        is_btrfs_filesystem=True,
        hardlink_supported=True,
        reflink_supported=False,
        btrfs_user_subvol_rm=True,
    )

    localhost_ssh = LOCALHOST_SSH_STATUS
    localhost_ssh_btrfs = LOCALHOST_SSH_STATUS_BTRFS

    nas_ssh = SshEndpointStatus.from_diagnostics(
        slug=SshEndpointSlug("nas"),
        diagnostics=SshEndpointDiagnostics(ssh_reachable=False),
    )

    laptop_vs = VolumeStatus(
        slug="laptop",
        config=config.volumes[VolumeSlug("laptop")],
        ssh_endpoint_status=localhost_ssh,
        diagnostics=VolumeDiagnostics(capabilities=_local_caps),
        errors=[],
    )
    laptop_system_vs = VolumeStatus(
        slug="laptop-system",
        config=config.volumes[VolumeSlug("laptop-system")],
        ssh_endpoint_status=localhost_ssh,
        diagnostics=VolumeDiagnostics(capabilities=_local_caps),
        errors=[],
    )
    usb_vs = VolumeStatus(
        slug="usb-drive",
        config=config.volumes[VolumeSlug("usb-drive")],
        ssh_endpoint_status=localhost_ssh_btrfs,
        diagnostics=VolumeDiagnostics(capabilities=_usb_caps),
        errors=[],
    )
    nas_vs = VolumeStatus(
        slug="nas-backup",
        config=config.volumes[VolumeSlug("nas-backup")],
        ssh_endpoint_status=nas_ssh,
        diagnostics=None,
        errors=[VolumeErrorKind.SSH_ENDPOINT_INACTIVE],
    )
    external_vs = VolumeStatus(
        slug="external-drive",
        config=config.volumes[VolumeSlug("external-drive")],
        ssh_endpoint_status=localhost_ssh,
        diagnostics=VolumeDiagnostics(capabilities=SENTINEL_MISSING_CAPS),
        errors=[VolumeErrorKind.SENTINEL_NOT_FOUND],
    )
    # Encrypted volume: device present, luks not unlocked, not mounted
    mount_encrypted_vs = VolumeStatus(
        slug="mount-encrypted",
        config=config.volumes[VolumeSlug("mount-encrypted")],
        ssh_endpoint_status=localhost_ssh,
        diagnostics=VolumeDiagnostics(
            capabilities=VolumeCapabilities(
                sentinel_exists=False,
                is_btrfs_filesystem=False,
                hardlink_supported=True,
                reflink_supported=False,
                btrfs_user_subvol_rm=False,
                mount=MountCapabilities(
                    device_present=True,
                    unlocked=False,
                    mounted=False,
                ),
            ),
        ),
        errors=[VolumeErrorKind.VOLUME_NOT_MOUNTED],
    )
    # Unencrypted volume: device present, mounted, active
    mount_unencrypted_vs = VolumeStatus(
        slug="mount-unencrypted",
        config=config.volumes[VolumeSlug("mount-unencrypted")],
        ssh_endpoint_status=localhost_ssh,
        diagnostics=VolumeDiagnostics(
            capabilities=VolumeCapabilities(
                sentinel_exists=True,
                is_btrfs_filesystem=False,
                hardlink_supported=True,
                reflink_supported=False,
                btrfs_user_subvol_rm=False,
                mount=MountCapabilities(
                    has_fstab_entry=True,
                    fstab_target="/mnt/usb-backup-mount",
                    device_present=True,
                    mounted=True,
                ),
            ),
        ),
        errors=[],
    )

    vol_statuses = {
        VolumeSlug("laptop"): laptop_vs,
        VolumeSlug("laptop-system"): laptop_system_vs,
        VolumeSlug("usb-drive"): usb_vs,
        VolumeSlug("nas-backup"): nas_vs,
        VolumeSlug("external-drive"): external_vs,
        VolumeSlug("mount-encrypted"): mount_encrypted_vs,
        VolumeSlug("mount-unencrypted"): mount_unencrypted_vs,
    }

    photos_src_ep = active_src_ep_status(SyncEndpointSlug("laptop-photos"), laptop_vs)
    photos_dst_ep = active_dst_ep_status(
        SyncEndpointSlug("usb-photos"),
        usb_vs,
        diagnostics=DestinationEndpointDiagnostics(
            endpoint_slug=SyncEndpointSlug("usb-photos"),
            sentinel_exists=True,
            endpoint_writable=True,
            staging=StagingDiagnostics(
                exists=True,
                is_subvolume=True,
                writable=True,
            ),
            snapshot_dirs=SnapshotDirsDiagnostics(exists=True, writable=True),
            latest=LatestSymlinkState(
                exists=True,
                raw_target="snapshots/2026-03-06T14:30:00.000Z",
                target_valid=True,
                snapshot=Snapshot.from_name("2026-03-06T14:30:00.000Z"),
            ),
        ),
    )

    music_src_ep = active_src_ep_status(SyncEndpointSlug("laptop-music"), laptop_vs)
    music_dst_ep = active_dst_ep_status(
        SyncEndpointSlug("usb-music"),
        usb_vs,
        diagnostics=DestinationEndpointDiagnostics(
            endpoint_slug=SyncEndpointSlug("usb-music"),
            sentinel_exists=True,
            endpoint_writable=True,
            snapshot_dirs=SnapshotDirsDiagnostics(exists=True, writable=True),
            latest=LatestSymlinkState(
                exists=True,
                raw_target="/dev/null",
            ),
        ),
    )

    laptop_root_src_ep = active_src_ep_status(
        SyncEndpointSlug("laptop-root"),
        laptop_system_vs,
    )

    sync_statuses = {
        SyncSlug("photos-to-usb"): SyncStatus(
            slug="photos-to-usb",
            config=config.syncs[SyncSlug("photos-to-usb")],
            source_endpoint_status=photos_src_ep,
            destination_endpoint_status=photos_dst_ep,
            destination_latest_snapshot=Snapshot.from_name("2026-03-06T14:30:00.000Z"),
            errors=[],
        ),
        SyncSlug("docs-to-nas"): SyncStatus(
            slug="docs-to-nas",
            config=config.syncs[SyncSlug("docs-to-nas")],
            source_endpoint_status=inactive_src_ep_status(
                SyncEndpointSlug("laptop-docs"),
                laptop_vs,
            ),
            destination_endpoint_status=inactive_dst_ep_status(
                SyncEndpointSlug("nas-docs"),
                nas_vs,
            ),
            errors=[SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE],
        ),
        SyncSlug("music-to-usb"): SyncStatus(
            slug="music-to-usb",
            config=config.syncs[SyncSlug("music-to-usb")],
            source_endpoint_status=music_src_ep,
            destination_endpoint_status=music_dst_ep,
            errors=[],
        ),
        SyncSlug("disabled-backup"): SyncStatus(
            slug="disabled-backup",
            config=config.syncs[SyncSlug("disabled-backup")],
            source_endpoint_status=inactive_src_ep_status(
                SyncEndpointSlug("laptop-root"),
                laptop_system_vs,
            ),
            destination_endpoint_status=inactive_dst_ep_status(
                SyncEndpointSlug("external-root"),
                external_vs,
            ),
            errors=[SyncErrorKind.DISABLED],
        ),
        SyncSlug("backup-to-encrypted"): SyncStatus(
            slug="backup-to-encrypted",
            config=config.syncs[SyncSlug("backup-to-encrypted")],
            source_endpoint_status=inactive_src_ep_status(
                SyncEndpointSlug("laptop-root"),
                laptop_system_vs,
            ),
            destination_endpoint_status=inactive_dst_ep_status(
                SyncEndpointSlug("mount-encrypted-dst"),
                mount_encrypted_vs,
            ),
            errors=[SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE],
        ),
        SyncSlug("backup-to-unencrypted"): SyncStatus(
            slug="backup-to-unencrypted",
            config=config.syncs[SyncSlug("backup-to-unencrypted")],
            source_endpoint_status=laptop_root_src_ep,
            destination_endpoint_status=active_dst_ep_status(
                SyncEndpointSlug("mount-unencrypted-dst"),
                mount_unencrypted_vs,
            ),
            errors=[],
        ),
    }

    return assemble_preflight_result(
        vol_statuses,
        sync_statuses,
        ssh_endpoint_statuses={
            # Standalone endpoints: SSH reachable, no tool probing
            SshEndpointSlug("bastion"): standalone_ssh_status(
                SshEndpointSlug("bastion"),
            ),
            SshEndpointSlug("bastion2"): standalone_ssh_status(
                SshEndpointSlug("bastion2"),
            ),
            SshEndpointSlug("nas-public"): standalone_ssh_status(
                SshEndpointSlug("nas-public"),
            ),
            SshEndpointSlug("orphan-server"): standalone_ssh_status(
                SshEndpointSlug("orphan-server"),
            ),
            **collect_ssh_endpoint_statuses(vol_statuses, sync_statuses),
        },
    )
