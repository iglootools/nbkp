"""
Integration tests: the steps of docs/usage.md to switch to a stronger engine.

``preflight check`` sends people to them, so they have to keep every version.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nbkp.config import (
    DEFAULT_IN_PLACE_SNAPSHOTS_DIR,
    Config,
    InPlaceSnapshotEngine,
    LocalVolume,
    RemoteVolume,
    RetentionConfig,
    RsyncSyncConfig,
    SnapshotEngine,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    VolumeInPlaceSnapshotsConfig,
    VolumeSlug,
)
from nbkp.identity.init_volumes import init_failed, init_volumes
from nbkp.identity.look import Surroundings
from nbkp.identity.scope import scope_of
from nbkp.lockfile import Lock
from nbkp.remote.resolution import resolve_all_endpoints
from tests._storage_fixtures import (
    DELETE_BTRFS_TREE_SCRIPT,
    REMOTE_BTRFS_PATH,
    REMOTE_XFS_PATH,
    ssh_exec,
    ssh_run,
)
from tests._whole_runs import run_nbkp

_T0 = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)
_LAPTOP, _DRIVE = VolumeSlug("laptop"), VolumeSlug("drive")
_BACKUP = "backups/photos"


def _run(config: Config, tmp_path: Path, day: int) -> None:
    now = _T0 + timedelta(days=day)
    assert run_nbkp(config, resolve_all_endpoints(config), tmp_path, now) is None


def _init(config: Config) -> None:
    around = Surroundings(
        config,
        resolve_all_endpoints(config),
        scope_of(config, tuple(config.volumes), tuple(config.syncs)),
        Lock(),
        system_disk=[_LAPTOP],
    )
    results = init_volumes(around, apply=True)
    assert not init_failed(results), results


def _backup_config(
    endpoint: SshEndpoint,
    volume: str,
    laptop: Path,
    engine: SnapshotEngine,
) -> Config:
    """Return a config that backs the laptop up to the drive."""
    return Config(
        ssh_endpoints={"test-server": endpoint},
        volumes={
            "laptop": LocalVolume(slug="laptop", path=str(laptop)),
            "drive": RemoteVolume(
                slug="drive",
                ssh_endpoint="test-server",
                path=volume,
            ),
        },
        sync_endpoints={
            "photos": SyncEndpoint(slug="photos", volume="laptop"),
            "copy": SyncEndpoint(
                slug="copy",
                volume="drive",
                subdir=_BACKUP,
                snapshots=SnapshotsConfig(
                    engine=engine,
                    retention_rules=RetentionConfig(last=2),
                ),
            ),
        },
        syncs={
            "photos": RsyncSyncConfig(
                slug="photos",
                source="photos",
                destination="copy",
            ),
        },
    )


@pytest.mark.slow
@pytest.mark.parametrize(
    ("volume", "weaker", "stronger"),
    [
        (f"{REMOTE_BTRFS_PATH}/switch", "hard-link", "btrfs"),
        (f"{REMOTE_BTRFS_PATH}/switch", "reflink", "btrfs"),
        (f"{REMOTE_XFS_PATH}/switch", "hard-link", "reflink"),
    ],
)
def test_the_versions_of_a_backup_outlive_a_switch(
    volume: str,
    weaker: SnapshotEngine,
    stronger: InPlaceSnapshotEngine,
    *,
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
) -> None:
    laptop = tmp_path / "laptop"
    laptop.mkdir()
    (laptop / "data").write_text("0")
    # One that no later run changes: only the last step of the switch gives it to the
    # new engine without copying it again.
    (laptop / "kept").write_text("kept")
    ssh_run(storage_endpoint, ["mkdir", "-p", volume])
    try:
        before = _backup_config(storage_endpoint, volume, laptop, weaker)
        _init(before)
        for day in (0, 1):
            (laptop / "data").write_text("0" * (day + 1))
            _run(before, tmp_path, day)

        after = _backup_config(storage_endpoint, volume, laptop, stronger)
        there = f"cd {volume}/{_BACKUP}"
        moves = stronger != "reflink"
        if moves:
            staging = "staging" if weaker == "reflink" else ""
            ssh_exec(
                storage_endpoint,
                f"{there} && mkdir before-{stronger}"
                f" && mv snapshots latest {staging} before-{stronger}/",
            )
        _init(after)
        old = f"before-{stronger}/latest" if moves else "latest"
        ssh_exec(
            storage_endpoint,
            f"{there} && cp -a --reflink=always {old}/. staging/",
        )
        # One more than `retention-rules` keeps, so that the last one prunes.
        for day in (2, 3, 4):
            (laptop / "data").write_text("0" * (day + 1))
            _run(after, tmp_path, day)

        versions = ssh_exec(
            storage_endpoint,
            f"{there} && cat snapshots/*/data && echo && cat latest/data latest/kept",
        )
        assert versions.stdout == "000000000\n00000kept"
        if moves:
            older = ssh_exec(
                storage_endpoint,
                f"{there}/before-{stronger} && cat snapshots/*/data",
            )
            assert older.stdout == "000"
    finally:
        ssh_run(storage_endpoint, ["sh", "-c", DELETE_BTRFS_TREE_SCRIPT, "sh", volume])


@pytest.mark.slow
def test_in_place_versions_outlive_a_switch(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
) -> None:
    laptop, volume = tmp_path / "laptop", f"{REMOTE_BTRFS_PATH}/switch"
    laptop.mkdir()

    def config(engine: InPlaceSnapshotEngine) -> Config:
        return Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={
                "laptop": LocalVolume(slug="laptop", path=str(laptop)),
                "drive": RemoteVolume(
                    slug="drive",
                    ssh_endpoint="test-server",
                    path=volume,
                    in_place_snapshots=VolumeInPlaceSnapshotsConfig(
                        engine=engine,
                        retention_rules=RetentionConfig(last=2),
                    ),
                ),
            },
            sync_endpoints={
                "photos": SyncEndpoint(slug="photos", volume="drive", subdir="photos"),
                "copy": SyncEndpoint(slug="copy", volume="laptop"),
            },
            syncs={
                "photos": RsyncSyncConfig(
                    slug="photos",
                    source="photos",
                    destination="copy",
                ),
            },
        ).with_in_place_snapshots()

    def edit(content: str) -> None:
        ssh_exec(storage_endpoint, f"printf {content} > {volume}/photos/data")

    ssh_run(storage_endpoint, ["mkdir", volume])
    try:
        ssh_run(storage_endpoint, ["btrfs", "subvolume", "create", f"{volume}/photos"])
        edit("0")
        _init(config("reflink"))
        _run(config("reflink"), tmp_path, 0)

        there = f"cd {volume}/{DEFAULT_IN_PLACE_SNAPSHOTS_DIR}/photos"
        ssh_exec(
            storage_endpoint,
            f"{there} && mkdir before-btrfs && mv snapshots latest before-btrfs/",
        )
        _init(config("btrfs"))
        for day in (1, 2, 3):
            edit("0" * (day + 1))
            _run(config("btrfs"), tmp_path, day)

        versions = ssh_exec(
            storage_endpoint,
            f"{there} && cat snapshots/*/data && echo && cat before-btrfs/latest/data",
        )
        assert versions.stdout == "0000000\n0"
    finally:
        ssh_run(storage_endpoint, ["sh", "-c", DELETE_BTRFS_TREE_SCRIPT, "sh", volume])
