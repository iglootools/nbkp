"""Tests for the packages that the syncs of a host need."""

import pytest

from nbkp.config import (
    CommandSyncConfig,
    Config,
    DatabaseService,
    DatabaseSyncConfig,
    GitSyncConfig,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    RsyncSyncConfig,
    SnapshotEngine,
    SnapshotsConfig,
    SyncConfig,
    SyncEndpoint,
)
from nbkp.preflight import backup_tools_on

_RSYNC = RsyncSyncConfig(slug="rsync", source="a", destination="b")


def _database(service: str) -> DatabaseSyncConfig:
    return DatabaseSyncConfig(slug=service, service=service, destination=service)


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
                for slug in ("a", "git", "mysql", "mariadb")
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
            RcloneSyncConfig(slug="rclone", service="cloud", source="a", path="x"),
            snapshots="btrfs",
        ),
        ["v"],
    )
    assert tools.apt == ("rsync", "btrfs-progs", "git", "openssh-client", "rclone")
    assert tools.dnf == ("rsync", "btrfs-progs", "git", "openssh-clients", "rclone")
    assert tools.unpackaged == ()


def test_a_disabled_sync_needs_nothing() -> None:
    disabled = GitSyncConfig(
        slug="git",
        destination="git",
        repositories=["https://git.example.com/notes.git"],
        enabled=False,
    )
    assert backup_tools_on(_config(_RSYNC, disabled), ["v"]).apt == ("rsync",)


def test_the_syncs_of_another_host_do_not_count() -> None:
    config = _config(CommandSyncConfig(slug="c", source="a", command=["restic"]))
    assert backup_tools_on(config, ["w"]).unpackaged == ()


def test_a_program_without_a_known_package_is_told() -> None:
    config = _config(
        _RSYNC,
        CommandSyncConfig(slug="c", source="a", command=["restic"]),
        snapshots="zfs",
    )
    tools = backup_tools_on(config, ["v"])
    assert tools.unpackaged == ("zfs", "restic")
    assert tools.apt == ("rsync",)


@pytest.mark.parametrize(
    ("services", "apt", "dnf"),
    [
        (["mysql"], ("default-mysql-client",), ("mysql",)),
        (
            ["mysql", "mariadb"],
            ("mariadb-client",),
            ("mariadb",),
        ),
    ],
)
def test_the_conflicting_clients_are_not_both_installed(
    services: list[str],
    apt: tuple[str, ...],
    dnf: tuple[str, ...],
) -> None:
    tools = backup_tools_on(_config(*map(_database, services)), ["v"])
    assert (tools.apt, tools.dnf) == (apt, dnf)
