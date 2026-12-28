"""Scenarios about destinations the backup user cannot write to (Layer 3)."""

from nbkp.config import (
    Config,
    LocalVolume,
    SnapshotsConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)
from nbkp.preflight import (
    DestinationEndpointDiagnostics,
    DestinationEndpointErrorKind,
    LatestSymlinkState,
    SnapshotDirsDiagnostics,
    StagingDiagnostics,
)
from nbkp.preflight.testkit.common import (
    LOCALHOST_SSH_STATUS,
    LOCALHOST_SSH_STATUS_BTRFS,
)
from nbkp.preflight.testkit.troubleshoot.scenario import (
    Scenario,
    ScenarioStatuses,
    SharedStatuses,
    broken_destination,
    healthy_caps,
    sync_from_laptop,
    volume_status,
)

_READ_ONLY_SNAPSHOT_DIRS = SnapshotDirsDiagnostics(exists=True, writable=False)
_LATEST_DEVNULL = LatestSymlinkState(exists=True, raw_target="/dev/null")


def _btrfs_statuses(config: Config, shared: SharedStatuses) -> ScenarioStatuses:
    usb7 = volume_status(
        config,
        VolumeSlug("usb-7"),
        LOCALHOST_SSH_STATUS_BTRFS,
        healthy_caps(btrfs=True, subvol_rm=True),
    )
    return ScenarioStatuses(
        volumes=(usb7,),
        syncs=(
            broken_destination(
                config,
                shared,
                SyncSlug("btrfs-permissions"),
                usb7,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-btrfs-perms"),
                    sentinel_exists=True,
                    endpoint_writable=False,
                    staging=StagingDiagnostics(
                        exists=True,
                        is_subvolume=True,
                        writable=False,
                    ),
                    snapshot_dirs=_READ_ONLY_SNAPSHOT_DIRS,
                    latest=_LATEST_DEVNULL,
                ),
                errors=[
                    DestinationEndpointErrorKind.NOT_WRITABLE,
                    DestinationEndpointErrorKind.STAGING_NOT_WRITABLE,
                    DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_WRITABLE,
                ],
            ),
        ),
    )


BTRFS_PERMISSIONS = Scenario(
    statuses=_btrfs_statuses,
    volumes=(LocalVolume(slug="usb-7", path="/mnt/usb-7"),),
    sync_endpoints=(
        SyncEndpoint(
            slug="dst-btrfs-perms",
            volume="usb-7",
            snapshots=SnapshotsConfig(engine="btrfs"),
        ),
    ),
    syncs=(sync_from_laptop("btrfs-permissions", "dst-btrfs-perms"),),
)


def _hardlink_statuses(config: Config, shared: SharedStatuses) -> ScenarioStatuses:
    usb8 = volume_status(
        config,
        VolumeSlug("usb-8"),
        LOCALHOST_SSH_STATUS,
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb8,),
        syncs=(
            broken_destination(
                config,
                shared,
                SyncSlug("hardlink-permissions"),
                usb8,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-hardlink-perms"),
                    sentinel_exists=True,
                    endpoint_writable=False,
                    snapshot_dirs=_READ_ONLY_SNAPSHOT_DIRS,
                    latest=_LATEST_DEVNULL,
                ),
                errors=[
                    DestinationEndpointErrorKind.NOT_WRITABLE,
                    DestinationEndpointErrorKind.SNAPSHOTS_DIR_NOT_WRITABLE,
                ],
            ),
        ),
    )


HARDLINK_PERMISSIONS = Scenario(
    statuses=_hardlink_statuses,
    volumes=(LocalVolume(slug="usb-8", path="/mnt/usb-8"),),
    sync_endpoints=(
        SyncEndpoint(
            slug="dst-hardlink-perms",
            volume="usb-8",
            snapshots=SnapshotsConfig(engine="hard-link"),
        ),
    ),
    syncs=(sync_from_laptop("hardlink-permissions", "dst-hardlink-perms"),),
)


def _no_snapshots_statuses(config: Config, shared: SharedStatuses) -> ScenarioStatuses:
    usb9 = volume_status(
        config,
        VolumeSlug("usb-9"),
        LOCALHOST_SSH_STATUS,
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb9,),
        syncs=(
            broken_destination(
                config,
                shared,
                SyncSlug("no-snap-permissions"),
                usb9,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-no-snap-perms"),
                    sentinel_exists=True,
                    endpoint_writable=False,
                ),
                errors=[DestinationEndpointErrorKind.NOT_WRITABLE],
            ),
        ),
    )


NO_SNAPSHOT_PERMISSIONS = Scenario(
    statuses=_no_snapshots_statuses,
    volumes=(LocalVolume(slug="usb-9", path="/mnt/usb-9"),),
    sync_endpoints=(SyncEndpoint(slug="dst-no-snap-perms", volume="usb-9"),),
    syncs=(sync_from_laptop("no-snap-permissions", "dst-no-snap-perms"),),
)
