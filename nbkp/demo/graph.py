"""
What the demo backs up beside its chain of rsync syncs: the parts of its graph.

Everything is on the storage host, which the config reaches as the chain does. The
end-to-end tests run the same graph.

A storage host without special rights can mount nothing. Its graph has hard links in
place of the snapshots of btrfs and reflinks, and folders in place of the drives.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum, auto

from nbkp.config import (
    REPOSITORY_DIR,
    BorgRetentionConfig,
    BorgService,
    BorgSyncConfig,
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
    SnapshotsConfig,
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
from nbkp.remote.testkit.constants import (
    REMOTE_BACKUP_PATH,
    REMOTE_BTRFS_PATH,
    REMOTE_DRIVES_PATH,
    REMOTE_XFS_PATH,
)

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

RESTIC_CREDENTIAL = CredentialId("demo-restic")
BORG_CREDENTIAL = CredentialId("demo-borg")

PACKAGES_FILE = "packages.txt"
"""What the command of the demo writes: the packages that the storage host has."""

SERVICES_ON_BTRFS = f"{REMOTE_BTRFS_PATH}/services"
"""Where the mirrors and the list of packages are, for btrfs to take their snapshots."""
SERVICES_ON_XFS = f"{REMOTE_XFS_PATH}/services"
"""Where the dumps are, for reflinks to take theirs."""
SERVICES_IN_FOLDER = f"{REMOTE_BACKUP_PATH}/services"
"""Where both are without special rights, for hard links to take their snapshots."""

RESTIC_REPOSITORY = f"{SERVICES_ON_XFS}/restic/{REPOSITORY_DIR}"
BORG_REPOSITORY = f"{SERVICES_ON_XFS}/borg/{REPOSITORY_DIR}"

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
_IN_FOLDER = VolumeSlug("stage-remote-services")
_MIRRORS = SyncEndpointSlug("ep-repositories")
_FORGE_MIRRORS = SyncEndpointSlug("ep-forge")
_DUMPS = SyncEndpointSlug("ep-databases")
_PACKAGES = SyncEndpointSlug("ep-packages")
_CHAIN_FILES = SyncEndpointSlug("ep-stage-remote-hl")
_BTRFS_VOLUMES = ("stage-remote-btrfs-snapshots", "stage-remote-btrfs-bare")
"""Those of the chain."""
_S3 = ServiceSlug("s3")
_FORGE = ServiceSlug("forge")
_DATABASE_SERVER = ServiceSlug("database-server")
_RESTIC = ServiceSlug("restic")
_RESTIC_FOLDER = SyncEndpointSlug("ep-restic")
_BORG = ServiceSlug("borg")
_BORG_FOLDER = SyncEndpointSlug("ep-borg")


class GraphPart(StrEnum):
    """A kind of backup that the demo can add to its chain of rsync syncs."""

    GIT = auto()
    FORGE = auto()
    DRIVES = auto()
    S3 = auto()
    DATABASE = auto()
    RESTIC = auto()
    BORG = auto()
    COMMAND = auto()


@dataclass(frozen=True)
class DriveUuids:
    """The filesystems of the drives that the config names by UUID."""

    plugged_in: str
    missing: str


@dataclass(frozen=True)
class _Place:
    """Where a part keeps what it gets from a server, and with which snapshots."""

    volume: RemoteVolume
    snapshots: SnapshotsConfig | None = None

    def endpoint(self, slug: SyncEndpointSlug, subdir: str) -> SyncEndpoint:
        return SyncEndpoint(
            slug=slug,
            volume=self.volume.slug,
            subdir=subdir,
            snapshots=self.snapshots,
        )

    def for_repository(self, slug: SyncEndpointSlug, subdir: str) -> SyncEndpoint:
        """Return an endpoint without snapshots, as a repository has its own."""
        return SyncEndpoint(slug=slug, volume=self.volume.slug, subdir=subdir)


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
    rsync_options: RsyncOptions | None = None,
    retention_rules: RetentionConfig | None = None,
    privileged: bool = True,
) -> Config:
    """
    Return *chain*, of ``build_chain_config``, with what each of *parts* backs up.

    The parts meet, when both are there: the drive gets the mirrors of the git and forge
    parts and what the command writes, and the S3 server and the repositories of restic
    and Borg the dumps of the database. *drives* is for the drives part, and
    *forge_url*, where this computer reaches Forgejo, for the forge part: each is left
    out without it.
    *rsync_options* and *retention_rules* are those of the chain.

    Without *privileged*, the storage host mounts nothing: the parts keep hard-link
    snapshots, and the drives are folders, which need no *drives*.
    """
    options = rsync_options if rsync_options is not None else RsyncOptions()
    forge = forge_url if GraphPart.FORGE in parts else None
    dumps = GraphPart.DATABASE in parts
    services_place = _place(_ON_BTRFS, retention_rules, privileged=privileged)
    dumps_place = _place(_ON_XFS, retention_rules, privileged=privileged)
    drive_volumes = _drive_volumes(drives) if privileged else _drive_folders()
    for_drive = {
        **({"repositories": _MIRRORS} if GraphPart.GIT in parts else {}),
        **({"forge": _FORGE_MIRRORS} if forge is not None else {}),
        **({"packages": _PACKAGES} if GraphPart.COMMAND in parts else {}),
    }
    fragments = [
        *([_git(services_place)] if GraphPart.GIT in parts else []),
        *([_forge(forge, services_place)] if forge is not None else []),
        *([_database(dumps_place)] if dumps else []),
        *([_command(services_place)] if GraphPart.COMMAND in parts else []),
        *(
            [_drives(drive_volumes, options, for_drive)]
            if GraphPart.DRIVES in parts and drive_volumes
            else []
        ),
        *([_s3(dumps=dumps)] if GraphPart.S3 in parts else []),
        *([_restic(dumps_place, dumps=dumps)] if GraphPart.RESTIC in parts else []),
        *([_borg(dumps_place, dumps=dumps)] if GraphPart.BORG in parts else []),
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
                if {*sync.ends} <= {*endpoints, *config.services}
            },
        },
    )


def without_btrfs(chain: Config) -> Config:
    """
    Return *chain*, of ``build_chain_config``, without its two volumes on btrfs.

    The syncs through them are left out, and the others are numbered again.
    """
    volumes = {s: v for s, v in chain.volumes.items() if s not in _BTRFS_VOLUMES}
    endpoints = {
        s: e for s, e in chain.sync_endpoints.items() if e.volume not in _BTRFS_VOLUMES
    }
    kept = [s for s in chain.syncs.values() if s.destination in endpoints]
    sources = [
        None,
        *(SyncEndpointSlug(s.destination) for s in kept if s.destination is not None),
    ]
    return Config(
        credential_provider=chain.credential_provider,
        credential_command=chain.credential_command,
        ssh_endpoints=chain.ssh_endpoints,
        volumes=volumes,
        sync_endpoints=endpoints,
        syncs=_by_slug(
            *(
                sync.model_copy(
                    update={
                        "slug": SyncSlug(f"step-{number}"),
                        "source": previous or sync.source,
                    },
                )
                for number, (sync, previous) in enumerate(
                    zip(kept, sources, strict=False),
                    start=1,
                )
            ),
        ),
    )


def _place(
    volume: VolumeSlug,
    retention_rules: RetentionConfig | None,
    *,
    privileged: bool,
) -> _Place:
    """Return where *volume* keeps its copies: a plain folder if not *privileged*."""
    if not privileged:
        return _Place(
            RemoteVolume(
                slug=_IN_FOLDER,
                ssh_endpoint=_STORAGE_HOST,
                path=SERVICES_IN_FOLDER,
            ),
            SnapshotsConfig(engine="hard-link", retention_rules=retention_rules),
        )
    on_btrfs = volume == _ON_BTRFS
    return _Place(
        RemoteVolume(
            slug=volume,
            ssh_endpoint=_STORAGE_HOST,
            path=SERVICES_ON_BTRFS if on_btrfs else SERVICES_ON_XFS,
            in_place_snapshots=VolumeInPlaceSnapshotsConfig(
                engine="btrfs" if on_btrfs else "reflink",
                retention_rules=retention_rules,
            ),
        ),
    )


def _git(place: _Place) -> _Fragment:
    """Mirror the repositories by their addresses."""
    return _Fragment(
        volumes={place.volume.slug: place.volume},
        sync_endpoints={_MIRRORS: place.endpoint(_MIRRORS, "repositories")},
        syncs=_by_slug(
            GitSyncConfig(
                slug="mirror-repositories",
                repositories=[f"git://127.0.0.1/{name}.git" for name in REPOSITORIES],
                destination=_MIRRORS,
            ),
        ),
    )


def _forge(url: str, place: _Place) -> _Fragment:
    """Mirror every repository of a user, which this computer lists. git uses SSH."""
    return _Fragment(
        volumes={place.volume.slug: place.volume},
        services={
            _FORGE: ForgejoService(
                slug=_FORGE,
                type="forgejo",
                url=url,
                ssh_url=f"ssh://git@127.0.0.1:{FORGEJO_SSH_PORT}",
            ),
        },
        sync_endpoints={_FORGE_MIRRORS: place.endpoint(_FORGE_MIRRORS, "forge")},
        syncs=_by_slug(
            ForgeSyncConfig(
                slug="mirror-forge",
                source=_FORGE,
                owners=[FORGEJO_USER],
                layout="flat",
                destination=_FORGE_MIRRORS,
            ),
        ),
    )


def _database(place: _Place) -> _Fragment:
    return _Fragment(
        volumes={place.volume.slug: place.volume},
        services={
            _DATABASE_SERVER: DatabaseService(
                slug=_DATABASE_SERVER,
                type="postgresql",
                host="127.0.0.1",
                user=DATABASE_USER,
                credential_id=DATABASE_CREDENTIAL,
            ),
        },
        sync_endpoints={_DUMPS: place.endpoint(_DUMPS, "databases")},
        syncs=_by_slug(
            DatabaseSyncConfig(
                slug="dump-database",
                source=_DATABASE_SERVER,
                databases=[DATABASE],
                destination=_DUMPS,
                # The password goes to the storage host, which is where the server is.
                allow_remote=True,
            ),
        ),
    )


def _command(place: _Place) -> _Fragment:
    """List the packages of the storage host, which no sync engine does."""
    return _Fragment(
        volumes={place.volume.slug: place.volume},
        sync_endpoints={
            # Without place.snapshots: a command may change a file in place, and with it
            # the hard links of the older snapshots.
            _PACKAGES: SyncEndpoint(
                slug=_PACKAGES,
                volume=place.volume.slug,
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


def _drive_volumes(uuids: DriveUuids | None) -> list[RemoteVolume]:
    """Return the three drives, or none without the *uuids* of two of them."""
    if uuids is None:
        return []
    return [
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


def _drive_folders() -> list[RemoteVolume]:
    """
    Return the three drives as folders.

    nbkp knows a drive that it does not mount by its sentinels alone, so a folder
    stands for one.
    """
    return [
        RemoteVolume(
            slug=slug,
            ssh_endpoint=_STORAGE_HOST,
            path=f"{REMOTE_DRIVES_PATH}/{slug}",
        )
        for slug in (DRIVE_PLUGGED_IN, DRIVE_MISSING, DRIVE_WRONG)
    ]


def _drives(
    volumes: Collection[RemoteVolume],
    options: RsyncOptions,
    folders: Mapping[str, SyncEndpointSlug],
) -> _Fragment:
    """Copy the chain's files to each drive, and *folders*, by name, to the first."""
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
                    destination=_S3,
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


def restic_repository(*, privileged: bool) -> str:
    """Return the folder of the storage host where the restic repository is."""
    return (
        RESTIC_REPOSITORY
        if privileged
        else f"{SERVICES_IN_FOLDER}/restic/{REPOSITORY_DIR}"
    )


def _restic(place: _Place, *, dumps: bool) -> _Fragment:
    """Back up to one repository, where each sync only deletes its own snapshots."""
    return _Fragment(
        volumes={place.volume.slug: place.volume},
        sync_endpoints={
            _RESTIC_FOLDER: place.for_repository(_RESTIC_FOLDER, "restic"),
        },
        services={
            _RESTIC: ResticService(
                slug=_RESTIC,
                type="restic",
                sync_endpoint=_RESTIC_FOLDER,
                credential_id=RESTIC_CREDENTIAL,
            ),
        },
        syncs=_by_slug(
            *(
                ResticSyncConfig(
                    slug=f"back-up-{name}-to-restic",
                    destination=_RESTIC,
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


def borg_repository(*, privileged: bool) -> str:
    """Return the folder of the storage host where the Borg repository is."""
    return (
        BORG_REPOSITORY if privileged else f"{SERVICES_IN_FOLDER}/borg/{REPOSITORY_DIR}"
    )


def _borg(place: _Place, *, dumps: bool) -> _Fragment:
    """Back up what :func:`_restic` does, to a Borg repository."""
    return _Fragment(
        volumes={place.volume.slug: place.volume},
        sync_endpoints={
            _BORG_FOLDER: place.for_repository(_BORG_FOLDER, "borg"),
        },
        services={
            _BORG: BorgService(
                slug=_BORG,
                type="borg",
                sync_endpoint=_BORG_FOLDER,
                credential_id=BORG_CREDENTIAL,
            ),
        },
        syncs=_by_slug(
            *(
                BorgSyncConfig(
                    slug=f"back-up-{name}-to-borg",
                    source=source,
                    destination=_BORG,
                    retention_rules=BorgRetentionConfig(last=5),
                    # The password goes to the storage host, where Borg runs.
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
