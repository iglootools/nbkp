"""Scenarios: drives and folders that are not those of the lock."""

from uuid import UUID

from nbkp.config import (
    Config,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    ServiceSlug,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)
from nbkp.fsprotocol import DESTINATION_SENTINEL
from nbkp.identity.cloud import FolderLook
from nbkp.identity.lock_update import PlaceConflict, SourceConflict
from nbkp.identity.look import PlaceLook
from nbkp.identity.places import FoundPlace, PlaceStatus
from nbkp.lockfile import CloudFolder
from nbkp.preflight import (
    DestinationEndpointDiagnostics,
    DestinationEndpointErrorKind,
    DestinationEndpointStatus,
    SourceEndpointDiagnostics,
    SourceEndpointErrorKind,
    SourceEndpointStatus,
    SyncErrorKind,
    SyncStatus,
    VolumeErrorKind,
    VolumeStatus,
)
from nbkp.preflight.testkit.common import (
    LOCALHOST_SSH_STATUS,
    inactive_dst_ep_status,
)
from nbkp.preflight.testkit.troubleshoot.scenario import (
    BOTH_ENDPOINTS_INACTIVE,
    LAPTOP_SRC,
    Scenario,
    ScenarioStatuses,
    SharedStatuses,
    healthy_caps,
    sync_from_laptop,
    volume_status,
)
from nbkp.syncengine.rclone.sharing import Sharing, SharingKind

_LOCKED_ID = UUID("3b0c8f4e-6a57-4d0e-9a3f-1f2d5c7b8e90")
_FOUND_ID = UUID("c41e0d52-7b68-4f1a-a2d9-6e3f8b907c15")


def _conflict(
    volume: VolumeSlug,
    name: VolumeSlug | SyncEndpointSlug,
    path: str,
    found: FoundPlace,
) -> PlaceConflict:
    look = PlaceLook(
        name,
        is_volume=name == volume,
        path=path,
        found=found,
        locked_id=_LOCKED_ID,
    )
    return PlaceConflict(volume, f"/mnt/{volume}", look)


def _destination_status(
    slug: str,
    volume: VolumeStatus,
    *errors: DestinationEndpointErrorKind,
) -> DestinationEndpointStatus:
    return DestinationEndpointStatus(
        endpoint_slug=SyncEndpointSlug(slug),
        volume_status=volume,
        diagnostics=DestinationEndpointDiagnostics(
            endpoint_slug=SyncEndpointSlug(slug),
            sentinel_exists=True,
            endpoint_writable=True,
        ),
        errors=list(errors),
    )


def _id_conflicts_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # A volume (Layer 2), and both kinds of endpoints (Layer 3): only the syncs that
    # use them stop.
    swapped, unknown, right = (
        volume_status(
            config,
            VolumeSlug(slug),
            LOCALHOST_SSH_STATUS,
            healthy_caps(),
            errors,
        )
        for slug, errors in (
            ("usb-swapped", (VolumeErrorKind.ID_CONFLICT,)),
            ("usb-unknown", (VolumeErrorKind.ID_UNKNOWN,)),
            ("usb-right", ()),
        )
    )
    another = FoundPlace(PlaceStatus.ANOTHER, _FOUND_ID)
    return ScenarioStatuses(
        volumes=(swapped, unknown, right),
        syncs=(
            *(
                SyncStatus(
                    slug=slug,
                    config=config.syncs[SyncSlug(slug)],
                    source_endpoint_status=shared.laptop_src_inactive,
                    destination_endpoint_status=inactive_dst_ep_status(
                        SyncEndpointSlug(f"dst-{slug}"),
                        volume,
                    ),
                    errors=list(BOTH_ENDPOINTS_INACTIVE),
                )
                for slug, volume in (
                    ("swapped-drive", swapped),
                    ("unknown-drive", unknown),
                )
            ),
            SyncStatus(
                slug="swapped-folders",
                config=config.syncs[SyncSlug("swapped-folders")],
                source_endpoint_status=SourceEndpointStatus(
                    endpoint_slug=LAPTOP_SRC,
                    volume_status=shared.laptop_active,
                    diagnostics=SourceEndpointDiagnostics(
                        endpoint_slug=LAPTOP_SRC,
                        sentinel_exists=True,
                    ),
                    errors=[SourceEndpointErrorKind.ID_CONFLICT],
                ),
                destination_endpoint_status=_destination_status(
                    "dst-swapped-folders",
                    right,
                    DestinationEndpointErrorKind.ID_CONFLICT,
                    DestinationEndpointErrorKind.SOURCE_CONFLICT,
                ),
                errors=list(BOTH_ENDPOINTS_INACTIVE),
            ),
        ),
        place_conflicts=(
            _conflict(
                VolumeSlug("usb-swapped"),
                VolumeSlug("usb-swapped"),
                ".",
                another,
            ),
            _conflict(
                VolumeSlug("laptop"),
                LAPTOP_SRC,
                ".",
                FoundPlace(PlaceStatus.WITHOUT_ID),
            ),
            _conflict(
                VolumeSlug("usb-right"),
                SyncEndpointSlug("dst-swapped-folders"),
                "backup",
                another,
            ),
        ),
        source_conflicts=(
            SourceConflict(
                SyncEndpointSlug("dst-swapped-folders"),
                (SyncSlug("swapped-folders"),),
                ("other-src",),
            ),
        ),
    )


ID_CONFLICTS = Scenario(
    statuses=_id_conflicts_statuses,
    volumes=(
        LocalVolume(slug="usb-swapped", path="/mnt/usb-swapped"),
        LocalVolume(slug="usb-unknown", path="/mnt/usb-unknown"),
        LocalVolume(slug="usb-right", path="/mnt/usb-right"),
    ),
    sync_endpoints=(
        SyncEndpoint(slug="dst-swapped-drive", volume="usb-swapped"),
        SyncEndpoint(slug="dst-unknown-drive", volume="usb-unknown"),
        SyncEndpoint(slug="dst-swapped-folders", volume="usb-right", subdir="backup"),
    ),
    syncs=(
        sync_from_laptop("swapped-drive", "dst-swapped-drive"),
        sync_from_laptop("unknown-drive", "dst-unknown-drive"),
        sync_from_laptop("swapped-folders", "dst-swapped-folders"),
    ),
)


def _cloud_folder_conflicts_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # Layer 4, by sync: the others still run.
    source = SourceEndpointStatus(
        endpoint_slug=LAPTOP_SRC,
        volume_status=shared.laptop_active,
        diagnostics=None,
        errors=[],
    )
    conflicts = {
        SyncSlug("other-cloud-folder"): (
            SyncErrorKind.SERVICE_ID_CONFLICT,
            FoundPlace(PlaceStatus.ANOTHER, _FOUND_ID),
            (),
        ),
        SyncSlug("shared-cloud-folder"): (
            SyncErrorKind.SERVICE_SHARED_UNSAFELY,
            FoundPlace(PlaceStatus.LOCKED, _LOCKED_ID),
            (
                (
                    SyncSlug("sharing-cloud-folder"),
                    Sharing(SharingKind.OVERLAPPING, "a.jpg"),
                ),
            ),
        ),
    }
    copy_of_another = SyncSlug("swapped-cloud-source")
    return ScenarioStatuses(
        syncs=tuple(
            SyncStatus(
                slug=slug,
                config=config.syncs[slug],
                source_endpoint_status=source,
                destination_endpoint_status=None,
                errors=[error],
            )
            for slug, error in (
                *((slug, error) for slug, (error, _, _) in conflicts.items()),
                (copy_of_another, SyncErrorKind.SERVICE_SOURCE_CONFLICT),
            )
        ),
        service_conflicts=tuple(
            FolderLook(
                slug,
                CloudFolder(ServiceSlug("photos-cloud"), slug),
                f"photos:{slug}",
                DESTINATION_SENTINEL,
                found,
                unshareable,
            )
            for slug, (_, found, unshareable) in conflicts.items()
        ),
        source_conflicts=(
            SourceConflict(
                CloudFolder(ServiceSlug("photos-cloud"), copy_of_another),
                (copy_of_another,),
                ("other-src",),
            ),
        ),
    )


CLOUD_FOLDER_CONFLICTS = Scenario(
    statuses=_cloud_folder_conflicts_statuses,
    services=(RcloneService(slug="photos-cloud", type="rclone", remote="photos"),),
    syncs=tuple(
        RcloneSyncConfig(
            slug=slug,
            source=LAPTOP_SRC,
            destination="photos-cloud",
            path=slug,
        )
        for slug in (
            "other-cloud-folder",
            "shared-cloud-folder",
            "swapped-cloud-source",
        )
    ),
)


def _lock_not_written_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # SyncErrorKind.LOCK_NOT_WRITTEN (Layer 4): only a run, which writes it, has this.
    usb = volume_status(
        config,
        VolumeSlug("usb-new"),
        LOCALHOST_SSH_STATUS,
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb,),
        syncs=(
            SyncStatus(
                slug="lock-not-written",
                config=config.syncs[SyncSlug("lock-not-written")],
                source_endpoint_status=SourceEndpointStatus(
                    endpoint_slug=LAPTOP_SRC,
                    volume_status=shared.laptop_active,
                    diagnostics=None,
                    errors=[],
                ),
                destination_endpoint_status=_destination_status(
                    "dst-lock-not-written",
                    usb,
                ),
                errors=[SyncErrorKind.LOCK_NOT_WRITTEN],
            ),
        ),
    )


LOCK_NOT_WRITTEN = Scenario(
    statuses=_lock_not_written_statuses,
    volumes=(LocalVolume(slug="usb-new", path="/mnt/usb-new"),),
    sync_endpoints=(SyncEndpoint(slug="dst-lock-not-written", volume="usb-new"),),
    syncs=(sync_from_laptop("lock-not-written", "dst-lock-not-written"),),
)
