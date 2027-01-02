"""Tests for the packages that the syncs of a host need."""

import pytest

from nbkp.config import (
    CommandSyncConfig,
    Config,
    DatabaseService,
    DatabaseSyncConfig,
    FscryptMountConfig,
    GitSyncConfig,
    GocryptfsMountConfig,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    RsyncSyncConfig,
    SnapshotEngine,
    SnapshotsConfig,
    SyncConfig,
    SyncEndpoint,
    VolumeSlug,
)
from nbkp.preflight import backup_tools_on

_RSYNC = RsyncSyncConfig(slug="rsync", source="a", destination="b")


def _database(service: str) -> DatabaseSyncConfig:
    return DatabaseSyncConfig(
        slug=service,
        source=service,
        destination=f"{service}-dumps",
    )


def _config(*syncs: SyncConfig, snapshots: SnapshotEngine | None = None) -> Config:
    return Config(
        volumes={slug: LocalVolume(slug=slug, path=f"/{slug}") for slug in "vw"},
        services={
            "cloud": RcloneService(slug="cloud", type="rclone", remote="cloud"),
            "mysql": DatabaseService(slug="mysql", type="mysql"),
            "mariadb": DatabaseService(slug="mariadb", type="mariadb"),
        },
        sync_endpoints={
            **{
                slug: SyncEndpoint(slug=slug, volume="v", subdir=slug)
                for slug in ("a", "git", "mysql-dumps", "mariadb-dumps")
            },
            "b": SyncEndpoint(
                slug="b",
                volume="v",
                subdir="b",
                snapshots=SnapshotsConfig(engine=snapshots) if snapshots else None,
            ),
        },
        syncs={sync.slug: sync for sync in syncs},
    )


def test_each_engine_brings_its_tools() -> None:
    tools = backup_tools_on(
        _config(
            _RSYNC,
            GitSyncConfig(
                slug="git",
                destination="git",
                repositories=["ssh://git@git.example.com/notes.git"],
            ),
            RcloneSyncConfig(slug="rclone", destination="cloud", source="a", path="x"),
            snapshots="btrfs",
        ),
        [VolumeSlug("v")],
    )
    for_all = ("rsync", "btrfs-progs", "git")
    assert tools.apt == (*for_all, "openssh-client", "rclone", "git-lfs")
    assert tools.dnf == (*for_all, "openssh-clients", "rclone", "git-lfs")
    assert tools.unpackaged == ()


@pytest.mark.parametrize(
    ("lfs", "packages"),
    [(True, ("git", "git-lfs")), (False, ("git",))],
)
def test_git_lfs_is_for_syncs_that_fetch_its_files(
    packages: tuple[str, ...],
    *,
    lfs: bool,
) -> None:
    sync = GitSyncConfig(
        slug="g",
        destination="git",
        repositories=["git://h/a"],
        lfs=lfs,
    )
    tools = backup_tools_on(_config(sync), [VolumeSlug("v")])
    assert tools.apt == tools.dnf == packages


def test_an_encrypted_folder_needs_gocryptfs_and_fuse() -> None:
    folder = GocryptfsMountConfig(encrypted_dir="/srv/docs", passphrase_id="docs")
    docs = LocalVolume(slug="docs", path="/mnt/docs", mount=folder)
    tools = backup_tools_on(Config(volumes={"docs": docs}), [docs.slug])
    assert tools.apt == tools.dnf == ("rsync", "gocryptfs", "fuse3")


def test_a_folder_that_its_filesystem_encrypts_needs_fscrypt() -> None:
    folder = FscryptMountConfig(passphrase_id="docs")
    docs = LocalVolume(slug="docs", path="/srv/docs", mount=folder)
    tools = backup_tools_on(Config(volumes={"docs": docs}), [docs.slug])
    assert tools.apt == tools.dnf == ("rsync", "fscrypt")


def test_a_disabled_sync_needs_nothing() -> None:
    disabled = GitSyncConfig(
        slug="git",
        destination="git",
        repositories=["https://git.example.com/notes.git"],
        enabled=False,
    )
    assert backup_tools_on(_config(_RSYNC, disabled), [VolumeSlug("v")]).apt == (
        "rsync",
    )


def test_the_syncs_of_another_host_do_not_count() -> None:
    config = _config(CommandSyncConfig(slug="c", source="a", command=["borg"]))
    assert backup_tools_on(config, [VolumeSlug("w")]).unpackaged == ()


def test_a_program_without_a_known_package_is_told() -> None:
    config = _config(
        _RSYNC,
        CommandSyncConfig(slug="c", source="a", command=["borg"]),
        snapshots="zfs",
    )
    tools = backup_tools_on(config, [VolumeSlug("v")])
    assert tools.unpackaged == ("zfs", "borg")
    assert tools.apt == ("rsync",)


@pytest.mark.parametrize("services", [["mysql"], ["mariadb"], ["mysql", "mariadb"]])
def test_mysql_is_dumped_with_the_client_of_mariadb(services: list[str]) -> None:
    """MySQL's own conflicts with it, on a host that needs both."""
    tools = backup_tools_on(_config(*map(_database, services)), [VolumeSlug("v")])
    assert (tools.apt, tools.dnf) == (("mariadb-client",), ("mariadb",))
