"""
What the demo backs up beside its chain of rsync syncs: the parts of its graph.

Everything is on the storage host, which the config reaches as the chain does. The
end-to-end tests run the same graph.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum, auto

from nbkp.config import (
    Config,
    CredentialId,
    DatabaseService,
    DatabaseSyncConfig,
    GitSyncConfig,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    RetentionConfig,
    RsyncOptions,
    RsyncSyncConfig,
    Service,
    ServiceSlug,
    SnapshotsConfig,
    SshEndpointSlug,
    SyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    UdisksMountConfig,
    Volume,
    VolumeSlug,
)
from nbkp.remote.testkit.constants import REMOTE_BACKUP_PATH

REPOSITORIES = ("notes", "website")
"""The repositories that the git server has."""

DATABASE = "notes"
DATABASE_USER = "demo"
DATABASE_CREDENTIAL = CredentialId("demo-database")

S3_PORT = 7070
S3_BUCKET = "backups"
S3_REMOTE = "demo-s3"
"""The name of the S3 server in rclone's configuration."""
RCLONE_CONFIG = ".config/nbkp-demo/rclone.conf"
"""That configuration, below the home directory on the storage host."""

DRIVE_PLUGGED_IN = VolumeSlug("drive-plugged-in")
DRIVE_MISSING = VolumeSlug("drive-missing")
DRIVE_WRONG = VolumeSlug("drive-wrong")
WRONG_DRIVE_LABEL = "backup-drive"
WRONG_DRIVE_PATH = f"/media/testuser/{WRONG_DRIVE_LABEL}"
"""Where udisks mounts any drive with that label."""

_STORAGE_HOST = SshEndpointSlug("via-bastion")
"""As the chain reaches it."""
_RECEIVED = VolumeSlug("stage-remote-services")
_MIRRORS = SyncEndpointSlug("ep-repositories")
_DUMPS = SyncEndpointSlug("ep-databases")
_CHAIN_FILES = SyncEndpointSlug("ep-stage-remote-hl")
_S3 = ServiceSlug("s3")
_DATABASE_SERVER = ServiceSlug("database-server")


class GraphPart(StrEnum):
    """A kind of backup that the demo can add to its chain of rsync syncs."""

    GIT = auto()
    DRIVES = auto()
    S3 = auto()
    DATABASE = auto()


@dataclass(frozen=True)
class DriveUuids:
    """The filesystems of the drives that the config names by UUID."""

    plugged_in: str
    missing: str


@dataclass(frozen=True)
class _Fragment:
    """What a part adds to the config."""

    volumes: Mapping[VolumeSlug, Volume] = field(default_factory=dict)
    services: Mapping[ServiceSlug, Service] = field(default_factory=dict)
    sync_endpoints: Mapping[SyncEndpointSlug, SyncEndpoint] = field(
        default_factory=dict,
    )
    syncs: Mapping[SyncSlug, SyncConfig] = field(default_factory=dict)


def extend_chain_config(
    chain: Config,
    parts: Collection[GraphPart],
    *,
    drives: DriveUuids | None = None,
    rsync_options: RsyncOptions | None = None,
    retention_rules: RetentionConfig | None = None,
) -> Config:
    """
    Return *chain*, of ``build_chain_config``, with what each of *parts* backs up.

    The parts meet: the drive gets the mirrors of the git repositories, and the S3
    server the dumps of the database, when both are there. *drives* is for the drives
    part, which is left out without it. *rsync_options* and *retention_rules* are those
    of the chain.
    """
    options = rsync_options if rsync_options is not None else RsyncOptions()
    fragments = [
        *([_received()] if {GraphPart.GIT, GraphPart.DATABASE} & {*parts} else []),
        *([_git(retention_rules)] if GraphPart.GIT in parts else []),
        *([_database()] if GraphPart.DATABASE in parts else []),
        *(
            [_drives(drives, options, mirrors=GraphPart.GIT in parts)]
            if GraphPart.DRIVES in parts and drives is not None
            else []
        ),
        *([_s3(dumps=GraphPart.DATABASE in parts)] if GraphPart.S3 in parts else []),
    ]
    # Built again rather than copied, for its references to be checked.
    return Config(
        credential_provider=chain.credential_provider,
        credential_command=chain.credential_command,
        ssh_endpoints=chain.ssh_endpoints,
        volumes={
            **chain.volumes,
            **{slug: v for f in fragments for slug, v in f.volumes.items()},
        },
        services={slug: s for f in fragments for slug, s in f.services.items()},
        sync_endpoints={
            **chain.sync_endpoints,
            **{slug: e for f in fragments for slug, e in f.sync_endpoints.items()},
        },
        syncs={
            **chain.syncs,
            **{slug: s for f in fragments for slug, s in f.syncs.items()},
        },
    )


def without_wrong_drive(config: Config) -> Config:
    """Return *config* without the drive that must not look like nbkp's."""
    endpoints = {
        slug: endpoint
        for slug, endpoint in config.sync_endpoints.items()
        if endpoint.volume != DRIVE_WRONG
    }
    return config.model_copy(
        update={
            "volumes": {s: v for s, v in config.volumes.items() if s != DRIVE_WRONG},
            "sync_endpoints": endpoints,
            "syncs": {
                slug: sync
                for slug, sync in config.syncs.items()
                if endpoints.keys() >= {*sync.endpoint_slugs}
            },
        },
    )


def _received() -> _Fragment:
    """Return the volume for what comes from a server."""
    return _Fragment(
        volumes={
            _RECEIVED: RemoteVolume(
                slug=_RECEIVED,
                ssh_endpoint=_STORAGE_HOST,
                path=f"{REMOTE_BACKUP_PATH}/services",
            ),
        },
    )


def _git(retention_rules: RetentionConfig | None) -> _Fragment:
    return _Fragment(
        sync_endpoints={
            _MIRRORS: SyncEndpoint(
                slug=_MIRRORS,
                volume=_RECEIVED,
                subdir="repositories",
                snapshots=SnapshotsConfig(
                    engine="hard-link",
                    retention_rules=retention_rules,
                ),
            ),
        },
        syncs=_by_slug(
            GitSyncConfig(
                slug="mirror-repositories",
                repositories=[f"git://127.0.0.1/{name}.git" for name in REPOSITORIES],
                destination=_MIRRORS,
            ),
        ),
    )


def _database() -> _Fragment:
    return _Fragment(
        services={
            _DATABASE_SERVER: DatabaseService(
                slug=_DATABASE_SERVER,
                type="postgresql",
                host="127.0.0.1",
                user=DATABASE_USER,
                credential_id=DATABASE_CREDENTIAL,
            ),
        },
        sync_endpoints={
            _DUMPS: SyncEndpoint(slug=_DUMPS, volume=_RECEIVED, subdir="databases"),
        },
        syncs=_by_slug(
            DatabaseSyncConfig(
                slug="dump-database",
                service=_DATABASE_SERVER,
                databases=[DATABASE],
                destination=_DUMPS,
                # The password goes to the storage host, which is where the server is.
                allow_remote=True,
            ),
        ),
    )


def _drives(
    uuids: DriveUuids,
    options: RsyncOptions,
    *,
    mirrors: bool,
) -> _Fragment:
    volumes = [
        *(
            # Without a path: nbkp finds where udisks mounts it.
            RemoteVolume(
                slug=slug,
                ssh_endpoint=_STORAGE_HOST,
                mount=UdisksMountConfig(device_uuid=uuid),
            )
            for slug, uuid in (
                (DRIVE_PLUGGED_IN, uuids.plugged_in),
                (DRIVE_MISSING, uuids.missing),
            )
        ),
        # Not mounted by nbkp, so only the sentinels tell which drive is there.
        RemoteVolume(
            slug=DRIVE_WRONG,
            ssh_endpoint=_STORAGE_HOST,
            path=WRONG_DRIVE_PATH,
        ),
    ]
    files = {volume.slug: f"ep-{volume.slug}" for volume in volumes}
    repositories = "ep-drive-repositories"
    return _Fragment(
        volumes={volume.slug: volume for volume in volumes},
        sync_endpoints={
            **{
                SyncEndpointSlug(endpoint): SyncEndpoint(
                    slug=endpoint,
                    volume=volume,
                    subdir="files",
                )
                for volume, endpoint in files.items()
            },
            **(
                {
                    SyncEndpointSlug(repositories): SyncEndpoint(
                        slug=repositories,
                        volume=DRIVE_PLUGGED_IN,
                        subdir="repositories",
                    ),
                }
                if mirrors
                else {}
            ),
        },
        syncs=_by_slug(
            *(
                RsyncSyncConfig(
                    slug=f"copy-to-{volume}",
                    source=_CHAIN_FILES,
                    destination=endpoint,
                    rsync_options=options,
                )
                for volume, endpoint in files.items()
            ),
            *(
                [
                    RsyncSyncConfig(
                        slug="copy-repositories-to-drive",
                        source=_MIRRORS,
                        destination=repositories,
                        rsync_options=options,
                    ),
                ]
                if mirrors
                else []
            ),
        ),
    )


def _s3(*, dumps: bool) -> _Fragment:
    return _Fragment(
        services={
            _S3: RcloneService(
                slug=_S3,
                type="rclone",
                remote=S3_REMOTE,
                config_file=f"~/{RCLONE_CONFIG}",
            ),
        },
        syncs=_by_slug(
            *(
                RcloneSyncConfig(
                    slug=f"upload-{name}-to-s3",
                    service=_S3,
                    source=source,
                    path=f"{S3_BUCKET}/{name}",
                )
                for name, source in (
                    ("files", _CHAIN_FILES),
                    *([("databases", _DUMPS)] if dumps else []),
                )
            ),
        ),
    )


def _by_slug(*syncs: SyncConfig) -> dict[SyncSlug, SyncConfig]:
    return {sync.slug: sync for sync in syncs}
