"""
Scenarios about snapshot layout.

Filesystem support, snapshot directories, and the ``latest`` symlink on either side of a
sync.
"""

from functools import partial

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RetentionConfig,
    RsyncSyncConfig,
    SnapshotsConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)
from nbkp.fsprotocol import Snapshot
from nbkp.preflight import (
    DestinationEndpointDiagnostics,
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
    DestinationEndpointWarningKind,
    LatestSymlinkState,
    SnapshotDirsDiagnostics,
    SourceEndpointDiagnostics,
    SourceEndpointErrorKind,
    SourceEndpointStatus,
    SshEndpointToolNeeds,
    StagingDiagnostics,
    SyncErrorKind,
    SyncStatus,
    ZfsDiagnostics,
)
from nbkp.preflight.testkit.common import (
    LOCALHOST_SSH_STATUS,
    LOCALHOST_SSH_STATUS_BTRFS,
    active_dst_ep_status,
    active_src_ep_status,
    inactive_dst_ep_status,
)
from nbkp.preflight.testkit.troubleshoot.scenario import (
    BOTH_ENDPOINTS_INACTIVE,
    LAPTOP_SRC,
    Scenario,
    ScenarioStatuses,
    SharedStatuses,
    broken_destination,
    healthy_caps,
    sync_from_laptop,
    volume_status,
)
from nbkp.preflight.testkit.troubleshoot.ssh import (
    BTRFS_HOST_TOOLS,
    ZFS_HOST_TOOLS,
    localhost_status,
    nas_status,
)

_HEALTHY_SNAPSHOT_DIRS = SnapshotDirsDiagnostics(exists=True, writable=True)
_LATEST_UNREADABLE = LatestSymlinkState(exists=True, unreadable="Permission denied")
_LATEST_DEVNULL = LatestSymlinkState(exists=True, raw_target="/dev/null")
_LATEST_DANGLING = LatestSymlinkState(
    exists=True,
    raw_target="snapshots/2024-01-01T00:00:00.000Z",
    target_valid=False,
)


def _hard_link_endpoint(
    slug: str,
    volume: str,
    subdir: str | None = None,
) -> SyncEndpoint:
    return SyncEndpoint(
        slug=slug,
        volume=volume,
        subdir=subdir,
        snapshots=SnapshotsConfig(engine="hard-link"),
    )


_NAS_BTRFS_MOUNT_SSH = nas_status(BTRFS_HOST_TOOLS, engines=("btrfs",))


def _btrfs_mount_issues_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # DestinationEndpointErrorKind.VOL_NOT_MOUNTED_USER_SUBVOL_RM + missing staging
    # + missing snapshots dir (Layer 3)
    nas = volume_status(
        config,
        VolumeSlug("nas-backup"),
        _NAS_BTRFS_MOUNT_SSH,
        healthy_caps(btrfs=True),
    )
    return ScenarioStatuses(
        syncs=(
            broken_destination(
                config,
                shared,
                SyncSlug("btrfs-mount-issues"),
                nas,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-btrfs-mount"),
                    sentinel_exists=True,
                    endpoint_writable=True,
                    staging=StagingDiagnostics(
                        exists=False,
                        is_subvolume=False,
                    ),
                    snapshot_dirs=SnapshotDirsDiagnostics(exists=False),
                    latest=_LATEST_DEVNULL,
                ),
                errors=[
                    DestinationEndpointErrorKind.VOL_NOT_MOUNTED_USER_SUBVOL_RM,
                    DestinationEndpointErrorKind.STAGING_NOT_FOUND,
                    DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND,
                ],
            ),
        ),
    )


BTRFS_MOUNT_ISSUES = Scenario(
    statuses=_btrfs_mount_issues_statuses,
    sync_endpoints=(
        SyncEndpoint(
            slug="dst-btrfs-mount",
            volume="nas-backup",
            subdir="btrfs-mount",
            snapshots=SnapshotsConfig(engine="btrfs"),
        ),
    ),
    syncs=(sync_from_laptop("btrfs-mount-issues", "dst-btrfs-mount"),),
)


def _hardlink_issues_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # DestinationEndpointErrorKind.VOL_NO_HARDLINK_SUPPORT + missing snapshots dir
    # (Layer 3)
    usb5 = volume_status(
        config,
        VolumeSlug("usb-5"),
        LOCALHOST_SSH_STATUS,
        healthy_caps(hardlinks=False),
    )
    return ScenarioStatuses(
        syncs=(
            broken_destination(
                config,
                shared,
                SyncSlug("hardlink-issues"),
                usb5,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-hardlink"),
                    sentinel_exists=True,
                    endpoint_writable=True,
                    snapshot_dirs=SnapshotDirsDiagnostics(exists=False),
                    latest=_LATEST_DEVNULL,
                ),
                errors=[
                    DestinationEndpointErrorKind.VOL_NO_HARDLINK_SUPPORT,
                    DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND,
                ],
            ),
        ),
    )


HARDLINK_ISSUES = Scenario(
    statuses=_hardlink_issues_statuses,
    volumes=(LocalVolume(slug="usb-5", path="/mnt/usb-5"),),
    sync_endpoints=(
        SyncEndpoint(
            slug="dst-hardlink",
            volume="usb-5",
            snapshots=SnapshotsConfig(
                engine="hard-link",
                retention_rules=RetentionConfig(last=5),
            ),
        ),
    ),
    syncs=(sync_from_laptop("hardlink-issues", "dst-hardlink"),),
)


def _snapshot_names_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # DestinationEndpointErrorKind.VOL_REFUSES_SNAPSHOT_NAMES (Layer 3)
    ntfs = volume_status(
        config,
        VolumeSlug("usb-ntfs"),
        LOCALHOST_SSH_STATUS,
        healthy_caps(),
    )
    return ScenarioStatuses(
        syncs=(
            broken_destination(
                config,
                shared,
                SyncSlug("snapshot-names-refused"),
                ntfs,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-usb-ntfs"),
                    sentinel_exists=True,
                    endpoint_writable=True,
                    snapshot_dirs=SnapshotDirsDiagnostics(exists=True, writable=True),
                    latest=_LATEST_DEVNULL,
                    snapshot_names_refused=True,
                ),
                errors=[DestinationEndpointErrorKind.VOL_REFUSES_SNAPSHOT_NAMES],
            ),
        ),
    )


SNAPSHOT_NAMES_REFUSED = Scenario(
    statuses=_snapshot_names_statuses,
    volumes=(LocalVolume(slug="usb-ntfs", path="/mnt/usb-ntfs"),),
    sync_endpoints=(_hard_link_endpoint("dst-usb-ntfs", "usb-ntfs"),),
    syncs=(sync_from_laptop("snapshot-names-refused", "dst-usb-ntfs"),),
)


def _reflink_issues_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # DestinationEndpointErrorKind.VOL_NO_REFLINK_SUPPORT on one volume, and a missing
    # staging/ on another that supports reflinks (Layer 3)
    ext4 = volume_status(
        config,
        VolumeSlug("usb-ext4"),
        LOCALHOST_SSH_STATUS,
        healthy_caps(),
    )
    xfs = volume_status(
        config,
        VolumeSlug("usb-xfs"),
        LOCALHOST_SSH_STATUS,
        healthy_caps(reflinks=True),
    )
    return ScenarioStatuses(
        syncs=(
            broken_destination(
                config,
                shared,
                SyncSlug("reflink-unsupported"),
                ext4,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-reflink-ext4"),
                    sentinel_exists=True,
                    endpoint_writable=True,
                    snapshot_dirs=_HEALTHY_SNAPSHOT_DIRS,
                    latest=_LATEST_DEVNULL,
                ),
                errors=[DestinationEndpointErrorKind.VOL_NO_REFLINK_SUPPORT],
            ),
            broken_destination(
                config,
                shared,
                SyncSlug("reflink-staging-missing"),
                xfs,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-reflink-xfs"),
                    sentinel_exists=True,
                    endpoint_writable=True,
                    staging=StagingDiagnostics(exists=False),
                    snapshot_dirs=_HEALTHY_SNAPSHOT_DIRS,
                    latest=_LATEST_DEVNULL,
                ),
                errors=[DestinationEndpointErrorKind.STAGING_NOT_FOUND],
            ),
        ),
    )


REFLINK_ISSUES = Scenario(
    statuses=_reflink_issues_statuses,
    volumes=(
        LocalVolume(slug="usb-ext4", path="/mnt/usb-ext4"),
        LocalVolume(slug="usb-xfs", path="/mnt/usb-xfs"),
    ),
    sync_endpoints=(
        SyncEndpoint(
            slug="dst-reflink-ext4",
            volume="usb-ext4",
            snapshots=SnapshotsConfig(engine="reflink"),
        ),
        SyncEndpoint(
            slug="dst-reflink-xfs",
            volume="usb-xfs",
            snapshots=SnapshotsConfig(engine="reflink"),
        ),
    ),
    syncs=(
        sync_from_laptop("reflink-unsupported", "dst-reflink-ext4"),
        sync_from_laptop("reflink-staging-missing", "dst-reflink-xfs"),
    ),
)


_ZFS_NEEDS = SshEndpointToolNeeds(snapshot_engines=frozenset({"zfs"}))
_ZFS_SNAPSHOTS = SnapshotsConfig(engine="zfs")
_ZFS_STAGING = StagingDiagnostics(exists=True, writable=True)


def _zfs_issues_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # SshEndpointErrorKind.ZFS_NOT_FOUND (Layer 1) on the NAS, then every
    # DestinationEndpointErrorKind of ZFS snapshots (Layer 3): a staging/ and a
    # snapshots/ that are ordinary directories, and a dataset with wrong settings
    nas = volume_status(
        config,
        VolumeSlug("nas-tank"),
        nas_status(BTRFS_HOST_TOOLS, engines=("zfs",)),
        healthy_caps(),
    )
    tank = volume_status(
        config,
        VolumeSlug("tank"),
        localhost_status(host_tools=ZFS_HOST_TOOLS, needs=_ZFS_NEEDS),
        healthy_caps(),
    )
    return ScenarioStatuses(
        syncs=(
            SyncStatus(
                slug="zfs-missing",
                config=config.syncs[SyncSlug("zfs-missing")],
                source_endpoint_status=shared.laptop_src_inactive,
                destination_endpoint_status=inactive_dst_ep_status(
                    SyncEndpointSlug("dst-zfs-nas"),
                    nas,
                ),
                errors=list(BOTH_ENDPOINTS_INACTIVE),
            ),
            broken_destination(
                config,
                shared,
                SyncSlug("zfs-not-a-dataset"),
                tank,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-zfs-plain"),
                    sentinel_exists=True,
                    endpoint_writable=True,
                    staging=_ZFS_STAGING,
                    zfs=ZfsDiagnostics(dataset="tank", snapdir="hidden"),
                    snapshot_dirs=SnapshotDirsDiagnostics(
                        exists=True,
                        links_to_zfs=False,
                    ),
                    latest=_LATEST_DEVNULL,
                ),
                errors=[
                    DestinationEndpointErrorKind.STAGING_NOT_ZFS_DATASET,
                    DestinationEndpointErrorKind.SNAPSHOTS_NOT_ZFS_LINK,
                ],
            ),
            broken_destination(
                config,
                shared,
                SyncSlug("zfs-dataset-settings"),
                tank,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-zfs-settings"),
                    sentinel_exists=True,
                    endpoint_writable=True,
                    staging=_ZFS_STAGING,
                    zfs=ZfsDiagnostics(
                        dataset="tank/photos",
                        snapdir="visible",
                        is_dataset_root=True,
                        permissions_missing=True,
                    ),
                    snapshot_dirs=SnapshotDirsDiagnostics(
                        exists=True,
                        links_to_zfs=True,
                    ),
                    latest=_LATEST_DEVNULL,
                ),
                errors=[
                    DestinationEndpointErrorKind.ZFS_SNAPDIR_NOT_HIDDEN,
                    DestinationEndpointErrorKind.ZFS_PERMISSIONS_MISSING,
                ],
            ),
        ),
    )


ZFS_ISSUES = Scenario(
    statuses=_zfs_issues_statuses,
    volumes=(
        LocalVolume(slug="tank", path="/tank"),
        RemoteVolume(slug="nas-tank", ssh_endpoint="nas", path="/tank"),
    ),
    sync_endpoints=(
        SyncEndpoint(slug="dst-zfs-nas", volume="nas-tank", snapshots=_ZFS_SNAPSHOTS),
        SyncEndpoint(
            slug="dst-zfs-plain",
            volume="tank",
            subdir="documents",
            snapshots=_ZFS_SNAPSHOTS,
        ),
        SyncEndpoint(
            slug="dst-zfs-settings",
            volume="tank",
            subdir="photos",
            snapshots=_ZFS_SNAPSHOTS,
        ),
    ),
    syncs=(
        sync_from_laptop("zfs-missing", "dst-zfs-nas"),
        sync_from_laptop("zfs-not-a-dataset", "dst-zfs-plain"),
        sync_from_laptop("zfs-dataset-settings", "dst-zfs-settings"),
    ),
)


def _source_latest_missing_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # SourceEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND + SNAPSHOTS_DIR_NOT_FOUND
    # (Layer 3)
    return ScenarioStatuses(
        syncs=(
            SyncStatus(
                slug="source-latest-missing",
                config=config.syncs[SyncSlug("source-latest-missing")],
                source_endpoint_status=SourceEndpointStatus(
                    endpoint_slug=SyncEndpointSlug("usb-btrfs-src"),
                    volume_status=shared.usb_drive,
                    diagnostics=SourceEndpointDiagnostics(
                        endpoint_slug=SyncEndpointSlug("usb-btrfs-src"),
                        sentinel_exists=True,
                        snapshot_dirs=SnapshotDirsDiagnostics(exists=False),
                        latest=LatestSymlinkState(exists=False),
                    ),
                    errors=[
                        SourceEndpointErrorKind.SNAPSHOTS_DIR_NOT_FOUND,
                        SourceEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND,
                    ],
                ),
                destination_endpoint_status=inactive_dst_ep_status(
                    SyncEndpointSlug("dst-src-latest"),
                    shared.nas_unreachable,
                ),
                errors=list(BOTH_ENDPOINTS_INACTIVE),
            ),
        ),
    )


SOURCE_LATEST_MISSING = Scenario(
    statuses=_source_latest_missing_statuses,
    sync_endpoints=(
        SyncEndpoint(
            slug="usb-btrfs-src",
            volume="usb-drive",
            # Subdir (not volume root) so it doesn't overlap the other usb-drive
            # source endpoints (hl-stage, src-latest-invalid, …).
            subdir="btrfs-src",
            snapshots=SnapshotsConfig(engine="btrfs"),
        ),
        SyncEndpoint(slug="dst-src-latest", volume="nas-backup", subdir="src-latest"),
    ),
    syncs=(
        RsyncSyncConfig(
            slug="source-latest-missing",
            source="usb-btrfs-src",
            destination="dst-src-latest",
        ),
    ),
)


def _dry_run_pending_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    upstream = SyncStatus(
        slug="dry-run-upstream",
        config=config.syncs[SyncSlug("dry-run-upstream")],
        source_endpoint_status=shared.laptop_src_inactive,
        destination_endpoint_status=active_dst_ep_status(
            SyncEndpointSlug("hl-stage"),
            shared.usb_drive,
            diagnostics=DestinationEndpointDiagnostics(
                endpoint_slug=SyncEndpointSlug("hl-stage"),
                sentinel_exists=True,
                endpoint_writable=True,
                snapshot_dirs=_HEALTHY_SNAPSHOT_DIRS,
                latest=_LATEST_DEVNULL,
            ),
        ),
        errors=[SyncErrorKind.SOURCE_ENDPOINT_INACTIVE],
    )
    # SyncErrorKind.DRY_RUN_SRC_EP_SNAPSHOT_PENDING (Layer 4): in a dry run the
    # upstream sync takes no snapshot, so hl-stage's latest stays /dev/null.
    pending = SyncStatus(
        slug="dry-run-pending",
        config=config.syncs[SyncSlug("dry-run-pending")],
        source_endpoint_status=SourceEndpointStatus(
            endpoint_slug=SyncEndpointSlug("hl-stage"),
            volume_status=shared.usb_drive,
            diagnostics=SourceEndpointDiagnostics(
                endpoint_slug=SyncEndpointSlug("hl-stage"),
                sentinel_exists=True,
                snapshot_dirs=_HEALTHY_SNAPSHOT_DIRS,
                latest=_LATEST_DEVNULL,
            ),
            errors=[],
        ),
        destination_endpoint_status=active_dst_ep_status(
            SyncEndpointSlug("dst-dry-run-pending"),
            shared.nas_reachable,
        ),
        errors=[SyncErrorKind.DRY_RUN_SRC_EP_SNAPSHOT_PENDING],
    )
    return ScenarioStatuses(syncs=(upstream, pending))


DRY_RUN_PENDING = Scenario(
    statuses=_dry_run_pending_statuses,
    sync_endpoints=(
        _hard_link_endpoint("hl-stage", "usb-drive", "stage"),
        SyncEndpoint(
            slug="dst-dry-run-pending",
            volume="nas-backup",
            subdir="dry-run-pending",
        ),
    ),
    syncs=(
        sync_from_laptop("dry-run-upstream", "hl-stage"),
        RsyncSyncConfig(
            slug="dry-run-pending",
            source="hl-stage",
            destination="dst-dry-run-pending",
        ),
    ),
)


def _dst_latest_missing_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    usb10 = volume_status(
        config,
        VolumeSlug("usb-10"),
        LOCALHOST_SSH_STATUS,
        healthy_caps(),
    )
    return ScenarioStatuses(
        syncs=(
            broken_destination(
                config,
                shared,
                SyncSlug("dst-latest-missing"),
                usb10,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-latest-missing"),
                    sentinel_exists=True,
                    endpoint_writable=True,
                    snapshot_dirs=_HEALTHY_SNAPSHOT_DIRS,
                    latest=LatestSymlinkState(exists=False),
                ),
                errors=[DestinationEndpointErrorKind.LATEST_SYMLINK_NOT_FOUND],
            ),
        ),
    )


DST_LATEST_MISSING = Scenario(
    statuses=_dst_latest_missing_statuses,
    volumes=(LocalVolume(slug="usb-10", path="/mnt/usb-10"),),
    sync_endpoints=(_hard_link_endpoint("dst-latest-missing", "usb-10"),),
    syncs=(sync_from_laptop("dst-latest-missing", "dst-latest-missing"),),
)


def _dst_latest_invalid_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    usb11 = volume_status(
        config,
        VolumeSlug("usb-11"),
        LOCALHOST_SSH_STATUS,
        healthy_caps(),
    )
    return ScenarioStatuses(
        syncs=(
            broken_destination(
                config,
                shared,
                SyncSlug("dst-latest-invalid"),
                usb11,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-latest-invalid"),
                    sentinel_exists=True,
                    endpoint_writable=True,
                    snapshot_dirs=_HEALTHY_SNAPSHOT_DIRS,
                    latest=_LATEST_DANGLING,
                ),
                errors=[DestinationEndpointErrorKind.LATEST_SYMLINK_INVALID],
            ),
        ),
    )


DST_LATEST_INVALID = Scenario(
    statuses=_dst_latest_invalid_statuses,
    volumes=(LocalVolume(slug="usb-11", path="/mnt/usb-11"),),
    sync_endpoints=(_hard_link_endpoint("dst-latest-invalid", "usb-11"),),
    syncs=(sync_from_laptop("dst-latest-invalid", "dst-latest-invalid"),),
)


def _latest_unreadable_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # LATEST_SYMLINK_UNREADABLE on both endpoints: the symlink is there, its
    # target could not be read.
    usb_latest = volume_status(
        config,
        VolumeSlug("usb-latest-unreadable"),
        LOCALHOST_SSH_STATUS,
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb_latest,),
        syncs=(
            SyncStatus(
                slug="latest-unreadable",
                config=config.syncs[SyncSlug("latest-unreadable")],
                source_endpoint_status=_snapshot_source_status(
                    shared,
                    SyncEndpointSlug("src-latest-unreadable"),
                    _LATEST_UNREADABLE,
                    [SourceEndpointErrorKind.LATEST_SYMLINK_UNREADABLE],
                ),
                destination_endpoint_status=DestinationEndpointStatus(
                    endpoint_slug=SyncEndpointSlug("dst-latest-unreadable"),
                    volume_status=usb_latest,
                    diagnostics=DestinationEndpointDiagnostics(
                        endpoint_slug=SyncEndpointSlug("dst-latest-unreadable"),
                        sentinel_exists=True,
                        endpoint_writable=True,
                        snapshot_dirs=_HEALTHY_SNAPSHOT_DIRS,
                        latest=_LATEST_UNREADABLE,
                    ),
                    errors=[DestinationEndpointErrorKind.LATEST_SYMLINK_UNREADABLE],
                ),
                errors=list(BOTH_ENDPOINTS_INACTIVE),
            ),
        ),
    )


def _snapshot_source_status(
    shared: SharedStatuses,
    endpoint_slug: SyncEndpointSlug,
    latest: LatestSymlinkState,
    errors: list[SourceEndpointErrorKind],
) -> SourceEndpointStatus:
    return SourceEndpointStatus(
        endpoint_slug=endpoint_slug,
        volume_status=shared.usb_drive,
        diagnostics=SourceEndpointDiagnostics(
            endpoint_slug=endpoint_slug,
            sentinel_exists=True,
            snapshot_dirs=_HEALTHY_SNAPSHOT_DIRS,
            latest=latest,
        ),
        errors=errors,
    )


def _src_latest_invalid_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # SourceEndpointErrorKind.LATEST_SYMLINK_INVALID on a source with no upstream
    usb13 = volume_status(
        config,
        VolumeSlug("usb-13"),
        LOCALHOST_SSH_STATUS,
        healthy_caps(),
    )
    return ScenarioStatuses(
        syncs=(
            SyncStatus(
                slug="src-latest-invalid",
                config=config.syncs[SyncSlug("src-latest-invalid")],
                source_endpoint_status=_snapshot_source_status(
                    shared,
                    SyncEndpointSlug("src-latest-invalid"),
                    _LATEST_DANGLING,
                    [SourceEndpointErrorKind.LATEST_SYMLINK_INVALID],
                ),
                destination_endpoint_status=active_dst_ep_status(
                    SyncEndpointSlug("dst-src-latest-invalid"),
                    usb13,
                ),
                errors=[SyncErrorKind.SOURCE_ENDPOINT_INACTIVE],
            ),
        ),
    )


SRC_LATEST_INVALID = Scenario(
    statuses=_src_latest_invalid_statuses,
    volumes=(LocalVolume(slug="usb-13", path="/mnt/usb-13"),),
    sync_endpoints=(
        _hard_link_endpoint("src-latest-invalid", "usb-drive", "invalid-latest"),
        SyncEndpoint(slug="dst-src-latest-invalid", volume="usb-13"),
    ),
    syncs=(
        RsyncSyncConfig(
            slug="src-latest-invalid",
            source="src-latest-invalid",
            destination="dst-src-latest-invalid",
        ),
    ),
)


def _src_devnull_no_upstream_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # SyncErrorKind.SRC_EP_LATEST_DEVNULL_NO_UPSTREAM (Layer 4): the source's
    # latest → /dev/null, and no upstream sync will ever replace it.
    usb12 = volume_status(
        config,
        VolumeSlug("usb-12"),
        LOCALHOST_SSH_STATUS,
        healthy_caps(),
    )
    return ScenarioStatuses(
        syncs=(
            SyncStatus(
                slug="src-devnull-no-upstream",
                config=config.syncs[SyncSlug("src-devnull-no-upstream")],
                source_endpoint_status=_snapshot_source_status(
                    shared,
                    SyncEndpointSlug("src-devnull-no-upstream"),
                    _LATEST_DEVNULL,
                    [],
                ),
                destination_endpoint_status=active_dst_ep_status(
                    SyncEndpointSlug("dst-devnull-no-upstream"),
                    usb12,
                ),
                errors=[SyncErrorKind.SRC_EP_LATEST_DEVNULL_NO_UPSTREAM],
            ),
        ),
    )


SRC_DEVNULL_NO_UPSTREAM = Scenario(
    statuses=_src_devnull_no_upstream_statuses,
    volumes=(LocalVolume(slug="usb-12", path="/mnt/usb-12"),),
    sync_endpoints=(
        _hard_link_endpoint("src-devnull-no-upstream", "usb-drive", "devnull-src"),
        SyncEndpoint(slug="dst-devnull-no-upstream", volume="usb-12"),
    ),
    syncs=(
        RsyncSyncConfig(
            slug="src-devnull-no-upstream",
            source="src-devnull-no-upstream",
            destination="dst-devnull-no-upstream",
        ),
    ),
)


def _fs_type_unknown_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # `stat -f` failed: DestinationEndpointErrorKind.VOL_FS_TYPE_UNKNOWN (Layer 3)
    usb15 = volume_status(
        config,
        VolumeSlug("usb-15"),
        LOCALHOST_SSH_STATUS_BTRFS,
        healthy_caps(btrfs=None),
    )
    return ScenarioStatuses(
        volumes=(usb15,),
        syncs=(
            SyncStatus(
                slug="fs-type-unknown",
                config=config.syncs[SyncSlug("fs-type-unknown")],
                source_endpoint_status=active_src_ep_status(
                    LAPTOP_SRC,
                    shared.laptop_active,
                ),
                destination_endpoint_status=DestinationEndpointStatus(
                    endpoint_slug=SyncEndpointSlug("dst-fs-unknown"),
                    volume_status=usb15,
                    diagnostics=DestinationEndpointDiagnostics(
                        endpoint_slug=SyncEndpointSlug("dst-fs-unknown"),
                        sentinel_exists=True,
                        endpoint_writable=True,
                    ),
                    errors=[DestinationEndpointErrorKind.VOL_FS_TYPE_UNKNOWN],
                ),
                errors=[SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE],
            ),
        ),
    )


FS_TYPE_UNKNOWN = Scenario(
    statuses=_fs_type_unknown_statuses,
    volumes=(LocalVolume(slug="usb-15", path="/mnt/usb-15"),),
    sync_endpoints=(
        SyncEndpoint(
            slug="dst-fs-unknown",
            volume="usb-15",
            snapshots=SnapshotsConfig(engine="btrfs"),
        ),
    ),
    syncs=(sync_from_laptop("fs-type-unknown", "dst-fs-unknown"),),
)


_WRITABLE_SNAPSHOT = "2024-01-01T00:00:00.000Z"


def _latest_snapshot_writable_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # DestinationEndpointWarningKind.LATEST_SNAPSHOT_WRITABLE: a warning on an
    # active endpoint, so the sync stays active.
    usb16 = volume_status(
        config,
        VolumeSlug("usb-16"),
        LOCALHOST_SSH_STATUS_BTRFS,
        healthy_caps(btrfs=True),
    )
    return ScenarioStatuses(
        volumes=(usb16,),
        syncs=(
            SyncStatus(
                slug="latest-snapshot-writable",
                config=config.syncs[SyncSlug("latest-snapshot-writable")],
                source_endpoint_status=active_src_ep_status(
                    LAPTOP_SRC,
                    shared.laptop_active,
                ),
                destination_endpoint_status=DestinationEndpointStatus(
                    endpoint_slug=SyncEndpointSlug("dst-latest-writable"),
                    volume_status=usb16,
                    diagnostics=DestinationEndpointDiagnostics(
                        endpoint_slug=SyncEndpointSlug("dst-latest-writable"),
                        sentinel_exists=True,
                        endpoint_writable=True,
                        staging=StagingDiagnostics(
                            exists=True,
                            is_subvolume=True,
                            writable=True,
                        ),
                        snapshot_dirs=_HEALTHY_SNAPSHOT_DIRS,
                        latest=LatestSymlinkState(
                            exists=True,
                            raw_target=f"snapshots/{_WRITABLE_SNAPSHOT}",
                            target_valid=True,
                            snapshot=Snapshot.from_name(_WRITABLE_SNAPSHOT),
                        ),
                        latest_snapshot_readonly=False,
                    ),
                    errors=[],
                    warnings=[DestinationEndpointWarningKind.LATEST_SNAPSHOT_WRITABLE],
                ),
                errors=[],
            ),
        ),
    )


LATEST_SNAPSHOT_WRITABLE = Scenario(
    statuses=_latest_snapshot_writable_statuses,
    volumes=(LocalVolume(slug="usb-16", path="/mnt/usb-16"),),
    sync_endpoints=(
        SyncEndpoint(
            slug="dst-latest-writable",
            volume="usb-16",
            snapshots=SnapshotsConfig(engine="btrfs"),
        ),
    ),
    syncs=(sync_from_laptop("latest-snapshot-writable", "dst-latest-writable"),),
)


def _permissions_status(
    config: Config,
    shared: SharedStatuses,
    sync: SyncSlug,
    volume: VolumeSlug,
    *,
    ignored: bool,
) -> ScenarioStatuses:
    """Return a warning on an active endpoint, so the sync stays active."""
    status = volume_status(config, volume, LOCALHOST_SSH_STATUS_BTRFS, healthy_caps())
    slug = SyncEndpointSlug(f"dst-{volume}")
    return ScenarioStatuses(
        volumes=(status,),
        syncs=(
            SyncStatus(
                slug=sync,
                config=config.syncs[sync],
                source_endpoint_status=active_src_ep_status(
                    LAPTOP_SRC,
                    shared.laptop_active,
                ),
                destination_endpoint_status=DestinationEndpointStatus(
                    endpoint_slug=slug,
                    volume_status=status,
                    diagnostics=DestinationEndpointDiagnostics(
                        endpoint_slug=slug,
                        sentinel_exists=True,
                        endpoint_writable=True,
                        snapshot_dirs=_HEALTHY_SNAPSHOT_DIRS,
                        latest=_LATEST_DEVNULL,
                        sentinel_executable=True,
                        permissions_ignored=ignored,
                    ),
                    errors=[],
                    warnings=[
                        DestinationEndpointWarningKind.PERMISSIONS_IGNORED
                        if ignored
                        else DestinationEndpointWarningKind.PERMISSIONS_NOT_KEPT,
                    ],
                ),
                errors=[],
            ),
        ),
    )


def _permissions_scenario(
    sync: SyncSlug,
    volume: VolumeSlug,
    path: str,
    *,
    ignored: bool,
) -> Scenario:
    return Scenario(
        statuses=partial(
            _permissions_status,
            sync=sync,
            volume=volume,
            ignored=ignored,
        ),
        volumes=(LocalVolume(slug=volume, path=path),),
        sync_endpoints=(_hard_link_endpoint(f"dst-{volume}", volume),),
        syncs=(sync_from_laptop(sync, f"dst-{volume}"),),
    )


PERMISSIONS_NOT_KEPT = _permissions_scenario(
    SyncSlug("permissions-not-kept"),
    VolumeSlug("ntfs-drive"),
    "/mnt/ntfs-drive",
    ignored=False,
)

PERMISSIONS_IGNORED = _permissions_scenario(
    SyncSlug("permissions-ignored"),
    VolumeSlug("windows-drive"),
    "/mnt/c/Backups",
    ignored=True,
)


LATEST_UNREADABLE = Scenario(
    statuses=_latest_unreadable_statuses,
    volumes=(
        LocalVolume(slug="usb-latest-unreadable", path="/mnt/usb-latest-unreadable"),
    ),
    sync_endpoints=(
        _hard_link_endpoint("src-latest-unreadable", "usb-drive", "unreadable-latest"),
        _hard_link_endpoint("dst-latest-unreadable", "usb-latest-unreadable"),
    ),
    syncs=(
        RsyncSyncConfig(
            slug="latest-unreadable",
            source="src-latest-unreadable",
            destination="dst-latest-unreadable",
        ),
    ),
)
