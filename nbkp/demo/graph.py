"""
What the demo backs up beside its chain of rsync syncs: the parts of its graph.

Everything is on the storage host, which the config reaches as the chain does. The
end-to-end tests run the same graph.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum, auto

from nbkp.config import (
    CommandSyncConfig,
    Config,
    CredentialId,
    DatabaseService,
    DatabaseSyncConfig,
    ForgejoService,
    ForgeSyncConfig,
    GitSyncConfig,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    ResticRetentionConfig,
    ResticService,
    ResticSyncConfig,
    RetentionConfig,
    RsyncOptions,
    RsyncSyncConfig,
    Service,
    ServiceSlug,
    SshEndpointSlug,
    SyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    UdisksMountConfig,
    Volume,
    VolumeInPlaceSnapshotsConfig,
    VolumeSlug,
)
from nbkp.remote.testkit.constants import REMOTE_BTRFS_PATH, REMOTE_XFS_PATH

REPOSITORIES = ("notes", "website")
"""The repositories that the git server has, and Forgejo too."""
FORGEJO_USER = "demo"
"""Who owns them on Forgejo."""
FORGEJO_SSH_PORT = 2222

DATABASE = "notes"
DATABASE_USER = "demo"
DATABASE_CREDENTIAL = CredentialId("demo-database")

S3_PORT = 7070
S3_BUCKET = "backups"
S3_REMOTE = "demo-s3"
"""The name of the S3 server in rclone's configuration."""
RCLONE_CONFIG = ".config/nbkp-demo/rclone.conf"
"""That configuration, below the home directory on the storage host."""

RESTIC_REPOSITORY = f"{REMOTE_XFS_PATH}/restic"
RESTIC_CREDENTIAL = CredentialId("demo-restic")

PACKAGES_FILE = "packages.txt"
"""What the command of the demo writes: the packages that the storage host has."""

SERVICES_ON_BTRFS = f"{REMOTE_BTRFS_PATH}/services"
"""Where the mirrors and the list of packages are, for btrfs to take their snapshots."""
SERVICES_ON_XFS = f"{REMOTE_XFS_PATH}/services"
"""Where the dumps are, for reflinks to take theirs."""

DRIVE_PLUGGED_IN = VolumeSlug("drive-plugged-in")
DRIVE_MISSING = VolumeSlug("drive-missing")
DRIVE_WRONG = VolumeSlug("drive-wrong")
WRONG_DRIVE_LABEL = "backup-drive"
WRONG_DRIVE_PATH = f"/media/testuser/{WRONG_DRIVE_LABEL}"
"""Where udisks mounts any drive with that label."""

_STORAGE_HOST = SshEndpointSlug("via-bastion")
"""As the chain reaches it."""
_ON_BTRFS = VolumeSlug("stage-remote-services-btrfs")
_ON_XFS = VolumeSlug("stage-remote-services-xfs")
_MIRRORS = SyncEndpointSlug("ep-repositories")
_FORGE_MIRRORS = SyncEndpointSlug("ep-forge")
_DUMPS = SyncEndpointSlug("ep-databases")
_PACKAGES = SyncEndpointSlug("ep-packages")
_CHAIN_FILES = SyncEndpointSlug("ep-stage-remote-hl")
_S3 = ServiceSlug("s3")
_FORGE = ServiceSlug("forge")
_DATABASE_SERVER = ServiceSlug("database-server")
_RESTIC = ServiceSlug("restic")


class GraphPart(StrEnum):
    """A kind of backup that the demo can add to its chain of rsync syncs."""

    GIT = auto()
    FORGE = auto()
    DRIVES = auto()
    S3 = auto()
    DATABASE = auto()
    RESTIC = auto()
    COMMAND = auto()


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
    forge_url: str | None = None,
    repository_id: str | None = None,
    rsync_options: RsyncOptions | None = None,
    retention_rules: RetentionConfig | None = None,
) -> Config:
    """
    Return *chain*, of ``build_chain_config``, with what each of *parts* backs up.

    The parts meet, when both are there: the drive gets the mirrors of the git and forge
    parts and what the command writes, and the S3 server and the restic repository the
    dumps of the database. *drives* is for the drives part, *forge_url*, where this
    computer reaches Forgejo, for the forge part, and *repository_id* for the restic
    part: each is left out without it.
    *rsync_options* and *retention_rules* are those of the chain.
    """
    options = rsync_options if rsync_options is not None else RsyncOptions()
    forge = forge_url if GraphPart.FORGE in parts else None
    dumps = GraphPart.DATABASE in parts
    for_drive = {
        **({"repositories": _MIRRORS} if GraphPart.GIT in parts else {}),
        **({"forge": _FORGE_MIRRORS} if forge is not None else {}),
        **({"packages": _PACKAGES} if GraphPart.COMMAND in parts else {}),
    }
    fragments = [
        *([_git(retention_rules)] if GraphPart.GIT in parts else []),
        *([_forge(forge, retention_rules)] if forge is not None else []),
        *([_database(retention_rules)] if dumps else []),
        *([_command(retention_rules)] if GraphPart.COMMAND in parts else []),
        *(
            [_drives(drives, options, for_drive)]
            if GraphPart.DRIVES in parts and drives is not None
            else []
        ),
        *([_s3(dumps=dumps)] if GraphPart.S3 in parts else []),
        *(
            [_restic(repository_id, dumps=dumps)]
            if GraphPart.RESTIC in parts and repository_id is not None
            else []
        ),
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


def _services_on_btrfs(
    retention_rules: RetentionConfig | None,
) -> dict[VolumeSlug, Volume]:
    return {
        _ON_BTRFS: RemoteVolume(
            slug=_ON_BTRFS,
            ssh_endpoint=_STORAGE_HOST,
            path=SERVICES_ON_BTRFS,
            in_place_snapshots=VolumeInPlaceSnapshotsConfig(
                engine="btrfs",
                retention_rules=retention_rules,
            ),
        ),
    }


def _git(retention_rules: RetentionConfig | None) -> _Fragment:
    """Mirror the repositories by their addresses."""
    return _Fragment(
        volumes=_services_on_btrfs(retention_rules),
        sync_endpoints={
            _MIRRORS: SyncEndpoint(
                slug=_MIRRORS,
                volume=_ON_BTRFS,
                subdir="repositories",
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


def _forge(url: str, retention_rules: RetentionConfig | None) -> _Fragment:
    """Mirror every repository of a user, which this computer lists. git uses SSH."""
    return _Fragment(
        volumes=_services_on_btrfs(retention_rules),
        services={
            _FORGE: ForgejoService(
                slug=_FORGE,
                type="forgejo",
                url=url,
                ssh_url=f"ssh://git@127.0.0.1:{FORGEJO_SSH_PORT}",
            ),
        },
        sync_endpoints={
            _FORGE_MIRRORS: SyncEndpoint(
                slug=_FORGE_MIRRORS,
                volume=_ON_BTRFS,
                subdir="forge",
            ),
        },
        syncs=_by_slug(
            ForgeSyncConfig(
                slug="mirror-forge",
                service=_FORGE,
                owners=[FORGEJO_USER],
                layout="flat",
                destination=_FORGE_MIRRORS,
            ),
        ),
    )


def _database(retention_rules: RetentionConfig | None) -> _Fragment:
    return _Fragment(
        volumes={
            _ON_XFS: RemoteVolume(
                slug=_ON_XFS,
                ssh_endpoint=_STORAGE_HOST,
                path=SERVICES_ON_XFS,
                in_place_snapshots=VolumeInPlaceSnapshotsConfig(
                    engine="reflink",
                    retention_rules=retention_rules,
                ),
            ),
        },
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
            _DUMPS: SyncEndpoint(slug=_DUMPS, volume=_ON_XFS, subdir="databases"),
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


def _command(retention_rules: RetentionConfig | None) -> _Fragment:
    """List the packages of the storage host, which no sync engine does."""
    return _Fragment(
        volumes=_services_on_btrfs(retention_rules),
        sync_endpoints={
            _PACKAGES: SyncEndpoint(
                slug=_PACKAGES,
                volume=_ON_BTRFS,
                subdir="packages",
            ),
        },
        syncs=_by_slug(
            CommandSyncConfig(
                slug="list-packages",
                destination=_PACKAGES,
                # A shell, for the redirection.
                command=[
                    "sh",
                    "-c",
                    f'dpkg-query --show > "$1/{PACKAGES_FILE}"',
                    "sh",
                    "{destination}",
                ],
                requires=["dpkg-query"],
            ),
        ),
    )


def _drives(
    uuids: DriveUuids,
    options: RsyncOptions,
    folders: Mapping[str, SyncEndpointSlug],
) -> _Fragment:
    """Copy the chain's files to each drive, and *folders*, by name, to the first."""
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
            **{
                SyncEndpointSlug(f"ep-drive-{name}"): SyncEndpoint(
                    slug=f"ep-drive-{name}",
                    volume=DRIVE_PLUGGED_IN,
                    subdir=name,
                )
                for name in folders
            },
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
                RsyncSyncConfig(
                    slug=f"copy-{name}-to-drive",
                    source=source,
                    destination=f"ep-drive-{name}",
                    rsync_options=options,
                )
                for name, source in folders.items()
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


def _restic(repository_id: str, *, dumps: bool) -> _Fragment:
    """Back up to one repository, where each sync only deletes its own snapshots."""
    return _Fragment(
        services={
            _RESTIC: ResticService(
                slug=_RESTIC,
                type="restic",
                repository=RESTIC_REPOSITORY,
                repository_id=repository_id,
                credential_id=RESTIC_CREDENTIAL,
            ),
        },
        syncs=_by_slug(
            *(
                ResticSyncConfig(
                    slug=f"back-up-{name}-to-restic",
                    service=_RESTIC,
                    source=source,
                    retention_rules=ResticRetentionConfig(last=5),
                    # The password goes to the storage host, where restic runs.
                    allow_remote=True,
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
