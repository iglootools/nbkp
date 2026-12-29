"""
Scenarios about the in-place snapshots.

Their place, and what each engine needs of the source it captures.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from nbkp.config import (
    Config,
    InPlaceSnapshotEngine,
    LocalVolume,
    RsyncSyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    VolumeInPlaceSnapshotsConfig,
    VolumeSlug,
)
from nbkp.preflight import (
    DestinationEndpointDiagnostics,
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
    LatestSymlinkState,
    SnapshotDirsDiagnostics,
    SourceCaptureDiagnostics,
    SourceEndpointDiagnostics,
    SourceEndpointErrorKind,
    SourceEndpointStatus,
    SyncErrorKind,
    SyncStatus,
    VolumeCapabilities,
    ZfsDiagnostics,
)
from nbkp.preflight.testkit.common import (
    LOCALHOST_SSH_STATUS_BTRFS,
    active_src_ep_status,
    inactive_dst_ep_status,
)
from nbkp.preflight.testkit.troubleshoot.scenario import (
    BOTH_ENDPOINTS_INACTIVE,
    Scenario,
    ScenarioStatuses,
    SharedStatuses,
    healthy_caps,
    volume_status,
)

_NONE_YET = LatestSymlinkState(exists=True, raw_target="/dev/null")


@dataclass(frozen=True)
class _Case:
    """A source, and why nbkp cannot take a snapshot of it."""

    volume: str
    source: str
    errors: tuple[DestinationEndpointErrorKind, ...]
    capture: SourceCaptureDiagnostics | None = None
    zfs: ZfsDiagnostics | None = None

    @property
    def is_set_up(self) -> bool:
        """Return whether the place for the snapshots is there."""
        return DestinationEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP not in (
            self.errors
        )


@dataclass(frozen=True)
class _Drive:
    """A volume that has snapshots of its sources."""

    volume: str
    engine: InPlaceSnapshotEngine
    capabilities: VolumeCapabilities


_DRIVES = (
    _Drive(
        "photo-drive",
        "reflink",
        healthy_caps(reflinks=True).model_copy(update={"filesystem_type": "apfs"}),
    ),
    _Drive(
        "work-drive",
        "btrfs",
        healthy_caps(btrfs=True, reflinks=True).model_copy(
            update={"filesystem_type": "btrfs"},
        ),
    ),
    _Drive(
        "pool",
        "zfs",
        healthy_caps().model_copy(update={"filesystem_type": "zfs"}),
    ),
    _Drive(
        "old-drive",
        "reflink",
        healthy_caps().model_copy(update={"filesystem_type": "ext2/ext3"}),
    ),
    _Drive(
        "copied-config",
        "btrfs",
        healthy_caps(reflinks=True).model_copy(update={"filesystem_type": "xfs"}),
    ),
)

_CASES = (
    _Case(
        "photo-drive",
        "camera",
        (DestinationEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP,),
        SourceCaptureDiagnostics(exists=True),
    ),
    _Case(
        "work-drive",
        "projects",
        (
            DestinationEndpointErrorKind.VOL_NOT_MOUNTED_USER_SUBVOL_RM,
            DestinationEndpointErrorKind.FOLDER_NOT_BTRFS_SUBVOLUME,
        ),
        SourceCaptureDiagnostics(exists=True, is_subvolume=False, owned=True),
    ),
    _Case(
        "work-drive",
        "shared",
        (
            DestinationEndpointErrorKind.FOLDER_NOT_OWNED,
            DestinationEndpointErrorKind.FOLDER_HOLDS_FILESYSTEMS,
        ),
        SourceCaptureDiagnostics(
            exists=True,
            is_subvolume=True,
            owned=False,
            other_filesystems=("/mnt/work-drive/shared/containers",),
        ),
    ),
    _Case(
        "pool",
        "records",
        (DestinationEndpointErrorKind.FOLDER_NOT_ZFS_DATASET,),
        SourceCaptureDiagnostics(exists=True),
        ZfsDiagnostics(dataset="pool", snapdir="hidden"),
    ),
    _Case(
        "pool",
        "ledgers",
        (
            DestinationEndpointErrorKind.ZFS_SNAPDIR_NOT_HIDDEN,
            DestinationEndpointErrorKind.ZFS_PERMISSIONS_MISSING,
        ),
        SourceCaptureDiagnostics(exists=True),
        ZfsDiagnostics(
            dataset="pool/ledgers",
            snapdir="disabled",
            permissions_missing=True,
        ),
    ),
    _Case(
        "old-drive",
        "letters",
        (DestinationEndpointErrorKind.VOL_NO_REFLINK_SUPPORT,),
    ),
    _Case(
        "copied-config",
        "scans",
        (DestinationEndpointErrorKind.VOL_NOT_BTRFS,),
    ),
)


def _statuses(config: Config, shared: SharedStatuses) -> ScenarioStatuses:
    # Every DestinationEndpointErrorKind about the in-place snapshots, and
    # SourceEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP (Layer 3)
    return ScenarioStatuses(
        syncs=tuple(
            status for case in _CASES for status in _case_statuses(case, config, shared)
        ),
    )


def _case_statuses(
    case: _Case,
    config: Config,
    shared: SharedStatuses,
) -> Sequence[SyncStatus]:
    drive = next(drive for drive in _DRIVES if drive.volume == case.volume)
    volume = volume_status(
        config,
        VolumeSlug(case.volume),
        LOCALHOST_SSH_STATUS_BTRFS,
        drive.capabilities,
    )
    snapshots = SyncEndpointSlug(f"{case.source}-in-place-snapshots")
    directories = SnapshotDirsDiagnostics(exists=case.is_set_up)
    latest = _NONE_YET if case.is_set_up else LatestSymlinkState(exists=False)
    taking, reading = SyncSlug(f"snapshot-{case.source}"), SyncSlug(case.source)
    return (
        SyncStatus(
            slug=taking,
            config=config.syncs[taking],
            source_endpoint_status=active_src_ep_status(
                SyncEndpointSlug(case.source),
                volume,
            ),
            destination_endpoint_status=DestinationEndpointStatus(
                endpoint_slug=snapshots,
                volume_status=volume,
                diagnostics=DestinationEndpointDiagnostics(
                    endpoint_slug=snapshots,
                    sentinel_exists=case.is_set_up,
                    endpoint_writable=case.is_set_up,
                    capture=case.capture,
                    zfs=case.zfs,
                    snapshot_dirs=directories,
                    latest=latest,
                ),
                errors=list(case.errors),
            ),
            errors=[SyncErrorKind.DESTINATION_ENDPOINT_INACTIVE],
        ),
        SyncStatus(
            slug=reading,
            config=config.syncs[reading],
            source_endpoint_status=SourceEndpointStatus(
                endpoint_slug=snapshots,
                volume_status=volume,
                diagnostics=SourceEndpointDiagnostics(
                    endpoint_slug=snapshots,
                    sentinel_exists=case.is_set_up,
                    snapshot_dirs=directories,
                    latest=latest,
                ),
                errors=(
                    []
                    if case.is_set_up
                    else [SourceEndpointErrorKind.IN_PLACE_SNAPSHOTS_NOT_SET_UP]
                ),
            ),
            destination_endpoint_status=inactive_dst_ep_status(
                SyncEndpointSlug(f"dst-{case.source}"),
                shared.nas_unreachable,
            ),
            errors=list(BOTH_ENDPOINTS_INACTIVE),
        ),
    )


IN_PLACE_SNAPSHOTS_ISSUES = Scenario(
    statuses=_statuses,
    volumes=tuple(
        LocalVolume(
            slug=drive.volume,
            path=f"/mnt/{drive.volume}",
            in_place_snapshots=VolumeInPlaceSnapshotsConfig(engine=drive.engine),
        )
        for drive in _DRIVES
    ),
    sync_endpoints=tuple(
        endpoint
        for case in _CASES
        for endpoint in (
            SyncEndpoint(slug=case.source, volume=case.volume, subdir=case.source),
            SyncEndpoint(
                slug=f"dst-{case.source}",
                volume="nas-backup",
                subdir=f"in-place-snapshots/{case.source}",
            ),
        )
    ),
    syncs=tuple(
        RsyncSyncConfig(
            slug=case.source,
            source=case.source,
            destination=f"dst-{case.source}",
        )
        for case in _CASES
    ),
)
