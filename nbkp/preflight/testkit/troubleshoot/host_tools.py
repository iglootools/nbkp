"""Scenarios about what a sync runs or needs: tools, services and credentials."""

from nbkp.config import (
    CommandSyncConfig,
    Config,
    DatabaseService,
    DatabaseSyncConfig,
    ForgeSyncConfig,
    GithubService,
    GitSyncConfig,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    ResticService,
    ResticSyncConfig,
    ServiceSlug,
    SnapshotsConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)
from nbkp.identity.places import FoundPlace, PlaceStatus
from nbkp.identity.services import AddressLook, RepositoryLook
from nbkp.lockfile import Repository, ServiceSource
from nbkp.preflight import (
    DestinationEndpointDiagnostics,
    DestinationEndpointErrorKind,
    LatestSymlinkState,
    SnapshotDirsDiagnostics,
    StagingDiagnostics,
    SyncErrorKind,
    SyncStatus,
)
from nbkp.preflight.testkit.common import (
    active_dst_ep_status,
    active_src_ep_status,
    inactive_dst_ep_status,
)
from nbkp.preflight.testkit.troubleshoot.scenario import (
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
    BTRFS_SNAPSHOT_NEEDS,
    HOST_TOOLS,
    MOUNT_NEEDS,
    UDISKS_TOOLS,
    localhost_status,
    nas_status,
)
from nbkp.syncengine.service import RefusalKind
from nbkp.syncengine.versions import OutdatedProgram, Version

# btrfs-not-detected and tools-missing keep the destination volume's errors empty
# although its SSH endpoint has tool errors, so the destination endpoint shows its own
# errors too.  In production, from_diagnostics() would short-circuit the volume to
# SSH_ENDPOINT_INACTIVE.  A missing rsync blocks no volume, there as here.

_NAS_RSYNC_MISSING_SSH = nas_status(
    HOST_TOOLS.model_copy(update={"has_rsync": False, "rsync_version_ok": False}),
)


def _rsync_missing_statuses(config: Config, shared: SharedStatuses) -> ScenarioStatuses:
    # SshEndpointErrorKind.RSYNC_NOT_FOUND (Layer 1 on NAS)
    nas = volume_status(
        config,
        VolumeSlug("nas-backup"),
        _NAS_RSYNC_MISSING_SSH,
        healthy_caps(),
    )
    return ScenarioStatuses(
        syncs=(
            SyncStatus(
                slug="rsync-missing",
                config=config.syncs[SyncSlug("rsync-missing")],
                source_endpoint_status=shared.laptop_src_inactive,
                destination_endpoint_status=inactive_dst_ep_status(
                    SyncEndpointSlug("dst-rsync-missing"),
                    nas,
                ),
                errors=[
                    SyncErrorKind.ENGINE_TOOL_UNAVAILABLE,
                    SyncErrorKind.SOURCE_ENDPOINT_INACTIVE,
                ],
            ),
        ),
    )


RSYNC_MISSING = Scenario(
    statuses=_rsync_missing_statuses,
    sync_endpoints=(
        SyncEndpoint(
            slug="dst-rsync-missing",
            volume="nas-backup",
            subdir="rsync-check",
        ),
    ),
    syncs=(sync_from_laptop("rsync-missing", "dst-rsync-missing"),),
)

_LOCALHOST_BTRFS_MISSING_SSH = localhost_status(needs=BTRFS_SNAPSHOT_NEEDS)


def _btrfs_not_detected_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # SshEndpointErrorKind.BTRFS_NOT_FOUND (Layer 1)
    # + DestinationEndpointErrorKind.VOL_NOT_BTRFS (Layer 3)
    # + DestinationEndpointErrorKind.STAGING_NOT_BTRFS_SUBVOLUME (Layer 3)
    usb3 = volume_status(
        config,
        VolumeSlug("usb-3"),
        _LOCALHOST_BTRFS_MISSING_SSH,
        healthy_caps(),
    )
    return ScenarioStatuses(
        syncs=(
            broken_destination(
                config,
                shared,
                SyncSlug("btrfs-not-detected"),
                usb3,
                DestinationEndpointDiagnostics(
                    endpoint_slug=SyncEndpointSlug("dst-btrfs-detect"),
                    sentinel_exists=True,
                    endpoint_writable=True,
                    staging=StagingDiagnostics(
                        exists=True,
                        is_subvolume=False,
                    ),
                    snapshot_dirs=SnapshotDirsDiagnostics(exists=True, writable=True),
                    latest=LatestSymlinkState(exists=True, raw_target="/dev/null"),
                ),
                errors=[
                    DestinationEndpointErrorKind.VOL_NOT_BTRFS,
                    DestinationEndpointErrorKind.STAGING_NOT_BTRFS_SUBVOLUME,
                ],
            ),
        ),
    )


BTRFS_NOT_DETECTED = Scenario(
    statuses=_btrfs_not_detected_statuses,
    volumes=(LocalVolume(slug="usb-3", path="/mnt/usb-3"),),
    sync_endpoints=(
        SyncEndpoint(
            slug="dst-btrfs-detect",
            volume="usb-3",
            snapshots=SnapshotsConfig(engine="btrfs"),
        ),
    ),
    syncs=(sync_from_laptop("btrfs-not-detected", "dst-btrfs-detect"),),
)

_LOCALHOST_TOOLS_MISSING_SSH = localhost_status(
    host_tools=HOST_TOOLS.model_copy(update={"has_stat": False, "has_findmnt": False}),
    needs=BTRFS_SNAPSHOT_NEEDS,
)


def _tools_missing_statuses(config: Config, shared: SharedStatuses) -> ScenarioStatuses:
    # SshEndpointErrorKind.STAT_NOT_FOUND + FINDMNT_NOT_FOUND (Layer 1)
    usb4 = volume_status(
        config,
        VolumeSlug("usb-4"),
        _LOCALHOST_TOOLS_MISSING_SSH,
        healthy_caps(hardlinks=False),
    )
    return ScenarioStatuses(
        syncs=(
            SyncStatus(
                slug="tools-missing",
                config=config.syncs[SyncSlug("tools-missing")],
                source_endpoint_status=shared.laptop_src_inactive,
                destination_endpoint_status=inactive_dst_ep_status(
                    SyncEndpointSlug("dst-tools"),
                    usb4,
                ),
                errors=[SyncErrorKind.SOURCE_ENDPOINT_INACTIVE],
            ),
        ),
    )


TOOLS_MISSING = Scenario(
    statuses=_tools_missing_statuses,
    volumes=(LocalVolume(slug="usb-4", path="/mnt/usb-4"),),
    sync_endpoints=(
        SyncEndpoint(
            slug="dst-tools",
            volume="usb-4",
            snapshots=SnapshotsConfig(engine="btrfs"),
        ),
    ),
    syncs=(sync_from_laptop("tools-missing", "dst-tools"),),
)

_NAS_RSYNC_OLD_SSH = nas_status(
    HOST_TOOLS.model_copy(update={"rsync_version_ok": False}),
)


def _rsync_too_old_statuses(config: Config, shared: SharedStatuses) -> ScenarioStatuses:
    # SshEndpointErrorKind.RSYNC_TOO_OLD (Layer 1 on NAS)
    nas = volume_status(
        config,
        VolumeSlug("nas-backup"),
        _NAS_RSYNC_OLD_SSH,
        healthy_caps(),
    )
    return ScenarioStatuses(
        syncs=(
            SyncStatus(
                slug="rsync-too-old",
                config=config.syncs[SyncSlug("rsync-too-old")],
                source_endpoint_status=shared.laptop_src_inactive,
                destination_endpoint_status=inactive_dst_ep_status(
                    SyncEndpointSlug("dst-rsync-old"),
                    nas,
                ),
                errors=[
                    SyncErrorKind.ENGINE_TOOL_UNAVAILABLE,
                    SyncErrorKind.SOURCE_ENDPOINT_INACTIVE,
                ],
            ),
        ),
    )


RSYNC_TOO_OLD = Scenario(
    statuses=_rsync_too_old_statuses,
    volumes=(LocalVolume(slug="usb-6", path="/mnt/usb-6"),),
    sync_endpoints=(SyncEndpoint(slug="dst-rsync-old", volume="usb-6"),),
    syncs=(sync_from_laptop("rsync-too-old", "dst-rsync-old"),),
)

# localhost with lsblk and udevadm missing (LSBLK_NOT_FOUND, UDEVADM_NOT_FOUND)
# while a mount-managed volume is configured.  Localhost errors do not cascade to the
# volume; the syncs on it carry SyncErrorKind.ENDPOINT_HOST_ERRORS instead.
_LOCALHOST_UDISKS_TOOLS_MISSING_SSH = localhost_status(
    mount_tools=UDISKS_TOOLS.model_copy(
        update={"has_lsblk": False, "has_udevadm": False},
    ),
    needs=MOUNT_NEEDS,
)


def _host_tool_errors_statuses(
    config: Config,
    shared: SharedStatuses,
) -> ScenarioStatuses:
    # SyncErrorKind.ENDPOINT_HOST_ERRORS (Layer 4; the fix lives at the SSH
    # endpoint layer)
    usb14 = volume_status(
        config,
        VolumeSlug("usb-14"),
        _LOCALHOST_UDISKS_TOOLS_MISSING_SSH,
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb14,),
        syncs=(
            SyncStatus(
                slug="host-tool-errors",
                config=config.syncs[SyncSlug("host-tool-errors")],
                source_endpoint_status=active_src_ep_status(
                    LAPTOP_SRC,
                    shared.laptop_active,
                ),
                destination_endpoint_status=active_dst_ep_status(
                    SyncEndpointSlug("dst-host-errors"),
                    usb14,
                ),
                errors=[SyncErrorKind.ENDPOINT_HOST_ERRORS],
            ),
        ),
    )


HOST_TOOL_ERRORS = Scenario(
    statuses=_host_tool_errors_statuses,
    volumes=(LocalVolume(slug="usb-14", path="/mnt/usb-14"),),
    sync_endpoints=(SyncEndpoint(slug="dst-host-errors", volume="usb-14"),),
    syncs=(sync_from_laptop("host-tool-errors", "dst-host-errors"),),
)

_LOCALHOST_PROGRAM_MISSING_SSH = localhost_status(
    host_tools=HOST_TOOLS.model_copy(update={"missing_programs": ("pg_dumpall",)}),
)


def _program_missing_statuses(
    config: Config,
    shared: SharedStatuses,  # noqa: ARG001 -- a scenario's signature
) -> ScenarioStatuses:
    # SyncErrorKind.ENGINE_TOOL_UNAVAILABLE (Layer 4), of a command sync: the host
    # itself has no error. The sync has no source, so no source status either.
    usb17 = volume_status(
        config,
        VolumeSlug("usb-17"),
        _LOCALHOST_PROGRAM_MISSING_SSH,
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb17,),
        syncs=(
            SyncStatus(
                slug="program-missing",
                config=config.syncs[SyncSlug("program-missing")],
                source_endpoint_status=None,
                destination_endpoint_status=active_dst_ep_status(
                    SyncEndpointSlug("dst-program-missing"),
                    usb17,
                ),
                errors=[SyncErrorKind.ENGINE_TOOL_UNAVAILABLE],
                missing_programs=("pg_dumpall",),
            ),
        ),
    )


PROGRAM_MISSING = Scenario(
    statuses=_program_missing_statuses,
    volumes=(LocalVolume(slug="usb-17", path="/mnt/usb-17"),),
    sync_endpoints=(SyncEndpoint(slug="dst-program-missing", volume="usb-17"),),
    syncs=(
        CommandSyncConfig(
            slug="program-missing",
            destination="dst-program-missing",
            command=["pg_dumpall", "--file={destination}/all.sql"],
        ),
    ),
)


_LOCALHOST_PROGRAM_TOO_OLD_SSH = localhost_status(
    host_tools=HOST_TOOLS.model_copy(
        update={"program_versions": {"git": Version((2, 7, 4))}},
    ),
)


def _program_too_old_statuses(
    config: Config,
    shared: SharedStatuses,  # noqa: ARG001 -- a scenario's signature
) -> ScenarioStatuses:
    # SyncErrorKind.ENGINE_TOOL_UNAVAILABLE (Layer 4): git is there, but too old.
    usb22 = volume_status(
        config,
        VolumeSlug("usb-22"),
        _LOCALHOST_PROGRAM_TOO_OLD_SSH,
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb22,),
        syncs=(
            SyncStatus(
                slug="program-too-old",
                config=config.syncs[SyncSlug("program-too-old")],
                source_endpoint_status=None,
                destination_endpoint_status=active_dst_ep_status(
                    SyncEndpointSlug("dst-program-too-old"),
                    usb22,
                ),
                errors=[SyncErrorKind.ENGINE_TOOL_UNAVAILABLE],
                outdated_programs=(
                    OutdatedProgram(
                        name="git",
                        version="2.7.4",
                        minimum_version="2.9",
                    ),
                ),
            ),
        ),
    )


PROGRAM_TOO_OLD = Scenario(
    statuses=_program_too_old_statuses,
    volumes=(LocalVolume(slug="usb-22", path="/mnt/usb-22"),),
    sync_endpoints=(SyncEndpoint(slug="dst-program-too-old", volume="usb-22"),),
    syncs=(
        GitSyncConfig(
            slug="program-too-old",
            destination="dst-program-too-old",
            repositories=["https://git.example.com/notes.git"],
        ),
    ),
)


def _service_unavailable_statuses(
    config: Config,
    shared: SharedStatuses,  # noqa: ARG001 -- a scenario's signature
) -> ScenarioStatuses:
    # SyncErrorKind.SERVICE_UNAVAILABLE (Layer 4): everything nbkp manages is there.
    usb18 = volume_status(
        config,
        VolumeSlug("usb-18"),
        localhost_status(),
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb18,),
        syncs=(
            SyncStatus(
                slug="service-unavailable",
                config=config.syncs[SyncSlug("service-unavailable")],
                source_endpoint_status=None,
                destination_endpoint_status=active_dst_ep_status(
                    SyncEndpointSlug("dst-service-unavailable"),
                    usb18,
                ),
                errors=[SyncErrorKind.SERVICE_UNAVAILABLE],
            ),
        ),
    )


SERVICE_UNAVAILABLE = Scenario(
    statuses=_service_unavailable_statuses,
    volumes=(LocalVolume(slug="usb-18", path="/mnt/usb-18"),),
    sync_endpoints=(SyncEndpoint(slug="dst-service-unavailable", volume="usb-18"),),
    syncs=(
        CommandSyncConfig(
            slug="service-unavailable",
            destination="dst-service-unavailable",
            command=["vdirsyncer", "sync"],
            available_when=["nc", "-z", "dav.example.com", "443"],
        ),
    ),
)


def _credential_missing_statuses(
    config: Config,
    shared: SharedStatuses,  # noqa: ARG001 -- a scenario's signature
) -> ScenarioStatuses:
    # SyncErrorKind.CREDENTIAL_UNAVAILABLE (Layer 4): the other syncs still run.
    usb19 = volume_status(
        config,
        VolumeSlug("usb-19"),
        localhost_status(),
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb19,),
        syncs=(
            SyncStatus(
                slug="credential-missing",
                config=config.syncs[SyncSlug("credential-missing")],
                source_endpoint_status=None,
                destination_endpoint_status=active_dst_ep_status(
                    SyncEndpointSlug("dst-credential-missing"),
                    usb19,
                ),
                errors=[SyncErrorKind.CREDENTIAL_UNAVAILABLE],
                missing_credentials=("dav-password",),
            ),
        ),
    )


CREDENTIAL_MISSING = Scenario(
    statuses=_credential_missing_statuses,
    volumes=(LocalVolume(slug="usb-19", path="/mnt/usb-19"),),
    sync_endpoints=(SyncEndpoint(slug="dst-credential-missing", volume="usb-19"),),
    syncs=(
        CommandSyncConfig(
            slug="credential-missing",
            destination="dst-credential-missing",
            command=["vdirsyncer", "sync"],
            credentials={"DAV_PASSWORD": "dav-password"},
        ),
    ),
)


def _service_refused_statuses(
    config: Config,
    shared: SharedStatuses,  # noqa: ARG001 -- a scenario's signature
) -> ScenarioStatuses:
    # SyncErrorKind.SERVICE_REFUSED (Layer 4): the other syncs still run.
    usb20 = volume_status(
        config,
        VolumeSlug("usb-20"),
        localhost_status(),
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb20,),
        syncs=(
            SyncStatus(
                slug="service-refused",
                config=config.syncs[SyncSlug("service-refused")],
                source_endpoint_status=None,
                destination_endpoint_status=active_dst_ep_status(
                    SyncEndpointSlug("dst-service-refused"),
                    usb20,
                ),
                errors=[SyncErrorKind.SERVICE_REFUSED],
                service_refusal="Bad credentials (HTTP 401)",
            ),
        ),
    )


def _config_file_refused_statuses(
    config: Config,
    shared: SharedStatuses,  # noqa: ARG001 -- a scenario's signature
) -> ScenarioStatuses:
    # SyncErrorKind.CONFIG_FILE_REFUSED (Layer 4): the other syncs still run.
    usb23 = volume_status(
        config,
        VolumeSlug("usb-23"),
        localhost_status(),
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb23,),
        syncs=(
            SyncStatus(
                slug="config-file-refused",
                config=config.syncs[SyncSlug("config-file-refused")],
                source_endpoint_status=None,
                destination_endpoint_status=active_dst_ep_status(
                    SyncEndpointSlug("dst-config-file-refused"),
                    usb23,
                ),
                errors=[SyncErrorKind.CONFIG_FILE_REFUSED],
                service_refusal="my-drive",
                refusal_kind=RefusalKind.FILE_RENEWS_SIGN_IN,
            ),
        ),
    )


CONFIG_FILE_REFUSED = Scenario(
    statuses=_config_file_refused_statuses,
    volumes=(LocalVolume(slug="usb-23", path="/mnt/usb-23"),),
    services=(
        RcloneService(
            slug="my-drive",
            type="rclone",
            remote="my-drive",
            config_file="~/.config/nbkp/rclone.conf",
            send_config_file=True,
            credential_id="rclone-config",
        ),
    ),
    sync_endpoints=(SyncEndpoint(slug="dst-config-file-refused", volume="usb-23"),),
    syncs=(
        RcloneSyncConfig(
            slug="config-file-refused",
            source="my-drive",
            destination="dst-config-file-refused",
            path="",
        ),
    ),
)


def _service_local_folder_statuses(
    config: Config,
    shared: SharedStatuses,  # noqa: ARG001 -- a scenario's signature
) -> ScenarioStatuses:
    # SyncErrorKind.SERVICE_LOCAL_FOLDER (Layer 4): the other syncs still run.
    usb26 = volume_status(
        config,
        VolumeSlug("usb-26"),
        localhost_status(),
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb26,),
        syncs=(
            SyncStatus(
                slug="service-local-folder",
                config=config.syncs[SyncSlug("service-local-folder")],
                source_endpoint_status=None,
                destination_endpoint_status=active_dst_ep_status(
                    SyncEndpointSlug("dst-service-local-folder"),
                    usb26,
                ),
                errors=[SyncErrorKind.SERVICE_LOCAL_FOLDER],
                service_refusal="/mnt/usb/documents",
            ),
        ),
    )


SERVICE_LOCAL_FOLDER = Scenario(
    statuses=_service_local_folder_statuses,
    volumes=(LocalVolume(slug="usb-26", path="/mnt/usb-26"),),
    services=(RcloneService(slug="my-alias", type="rclone", remote="my-alias"),),
    sync_endpoints=(SyncEndpoint(slug="dst-service-local-folder", volume="usb-26"),),
    syncs=(
        RcloneSyncConfig(
            slug="service-local-folder",
            source="my-alias",
            destination="dst-service-local-folder",
            path="",
        ),
    ),
)


def _another_repository_statuses(
    config: Config,
    shared: SharedStatuses,  # noqa: ARG001 -- a scenario's signature
) -> ScenarioStatuses:
    # SyncErrorKind.SERVICE_ID_CONFLICT (Layer 4): the other syncs still run.
    usb25 = volume_status(
        config,
        VolumeSlug("usb-25"),
        localhost_status(),
        healthy_caps(),
    )
    slug = SyncSlug("another-repository")
    return ScenarioStatuses(
        volumes=(usb25,),
        syncs=(
            SyncStatus(
                slug=slug,
                config=config.syncs[slug],
                source_endpoint_status=active_src_ep_status(
                    SyncEndpointSlug("src-another-repository"),
                    usb25,
                ),
                destination_endpoint_status=None,
                errors=[SyncErrorKind.SERVICE_ID_CONFLICT],
            ),
        ),
        service_conflicts=(
            RepositoryLook(
                slug,
                Repository(ServiceSlug("my-bucket")),
                "s3:https://s3.example.com/my-bucket/documents",
                FoundPlace(PlaceStatus.ANOTHER, "5d0c1f7b2e" + "0" * 54),
            ),
        ),
    )


ANOTHER_REPOSITORY = Scenario(
    statuses=_another_repository_statuses,
    volumes=(LocalVolume(slug="usb-25", path="/mnt/usb-25"),),
    services=(
        ResticService(
            slug="my-bucket",
            type="restic",
            repository="s3:https://s3.example.com/my-bucket/documents",
            credential_id="documents-restic",
        ),
    ),
    sync_endpoints=(SyncEndpoint(slug="src-another-repository", volume="usb-25"),),
    syncs=(
        ResticSyncConfig(
            slug="another-repository",
            destination="my-bucket",
            source="src-another-repository",
        ),
    ),
)


def _moved_database_statuses(
    config: Config,
    shared: SharedStatuses,  # noqa: ARG001 -- a scenario's signature
) -> ScenarioStatuses:
    # SyncErrorKind.SERVICE_ID_CONFLICT (Layer 4): the other syncs still run.
    usb27 = volume_status(
        config,
        VolumeSlug("usb-27"),
        localhost_status(),
        healthy_caps(),
    )
    slug = SyncSlug("moved-database")
    return ScenarioStatuses(
        volumes=(usb27,),
        syncs=(
            SyncStatus(
                slug=slug,
                config=config.syncs[slug],
                source_endpoint_status=None,
                destination_endpoint_status=active_dst_ep_status(
                    SyncEndpointSlug("dst-moved-database"),
                    usb27,
                ),
                errors=[SyncErrorKind.SERVICE_ID_CONFLICT],
            ),
        ),
        service_conflicts=(
            AddressLook(
                slug,
                ServiceSource(ServiceSlug("shop-db")),
                address="db2.example.com:5432",
                locked_address="db.example.com:5432",
                found=FoundPlace(PlaceStatus.ANOTHER),
            ),
        ),
    )


MOVED_DATABASE = Scenario(
    statuses=_moved_database_statuses,
    volumes=(LocalVolume(slug="usb-27", path="/mnt/usb-27"),),
    services=(
        DatabaseService(
            slug="shop-db",
            type="postgresql",
            host="db2.example.com",
            port=5432,
            user="backup",
        ),
    ),
    sync_endpoints=(SyncEndpoint(slug="dst-moved-database", volume="usb-27"),),
    syncs=(
        DatabaseSyncConfig(
            slug="moved-database",
            source="shop-db",
            destination="dst-moved-database",
        ),
    ),
)


_GITHUB = GithubService(slug="github", type="github", credential_id="github-token")

SERVICE_REFUSED = Scenario(
    statuses=_service_refused_statuses,
    volumes=(LocalVolume(slug="usb-20", path="/mnt/usb-20"),),
    services=(_GITHUB,),
    sync_endpoints=(SyncEndpoint(slug="dst-service-refused", volume="usb-20"),),
    syncs=(
        ForgeSyncConfig(
            slug="service-refused",
            source="github",
            destination="dst-service-refused",
        ),
    ),
)


def _engine_extra_missing_statuses(
    config: Config,
    shared: SharedStatuses,  # noqa: ARG001 -- a scenario's signature
) -> ScenarioStatuses:
    # SyncErrorKind.ENGINE_EXTRA_MISSING (Layer 4): the other syncs still run.
    usb21 = volume_status(
        config,
        VolumeSlug("usb-21"),
        localhost_status(),
        healthy_caps(),
    )
    return ScenarioStatuses(
        volumes=(usb21,),
        syncs=(
            SyncStatus(
                slug="engine-extra-missing",
                config=config.syncs[SyncSlug("engine-extra-missing")],
                source_endpoint_status=None,
                destination_endpoint_status=active_dst_ep_status(
                    SyncEndpointSlug("dst-engine-extra-missing"),
                    usb21,
                ),
                errors=[SyncErrorKind.ENGINE_EXTRA_MISSING],
            ),
        ),
    )


ENGINE_EXTRA_MISSING = Scenario(
    statuses=_engine_extra_missing_statuses,
    volumes=(LocalVolume(slug="usb-21", path="/mnt/usb-21"),),
    services=(_GITHUB,),
    sync_endpoints=(SyncEndpoint(slug="dst-engine-extra-missing", volume="usb-21"),),
    syncs=(
        ForgeSyncConfig(
            slug="engine-extra-missing",
            source="github",
            destination="dst-engine-extra-missing",
        ),
    ),
)
