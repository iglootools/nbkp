"""Integration tests: hard-link snapshots on the storage host."""

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RetentionConfig,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.fsprotocol import Snapshot
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import REMOTE_BACKUP_PATH
from nbkp.snapshotengine.common import (
    find_prunable_snapshots,
    list_snapshots,
    prune_snapshots,
    read_latest_symlink,
    update_latest_symlink,
)
from nbkp.snapshotengine.directories import (
    cleanup_orphaned_snapshots,
    delete_snapshot,
)
from nbkp.snapshotengine.hardlink.engine import create_snapshot_dir
from nbkp.sync.testkit.seed import create_seed_sentinels
from nbkp.syncengine.rsync.command import run_rsync
from tests._storage_fixtures import assert_sentinels_after_sync, ssh_exec, ssh_run

_T0 = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)
"""The clock snapshots are named from, rather than the wall clock, which could step
backwards between two snapshots and reverse their order."""


def _at(seconds: int) -> datetime:
    """Return the clock *seconds* after :data:`_T0`, for a test's later snapshots."""
    return _T0 + timedelta(seconds=seconds)


def _make_hl_config(
    src_path: str,
    remote_hl_volume: RemoteVolume,
    storage_endpoint: SshEndpoint,
    retention_rules: RetentionConfig | None = RetentionConfig(last=5),  # noqa: B008 -- immutable
) -> tuple[RsyncSyncConfig, Config, ResolvedEndpoints]:
    """Build hard-link config and create seed sentinels."""
    src_vol = LocalVolume(slug="src", path=src_path)
    sync = RsyncSyncConfig(
        slug="test-sync",
        source="ep-src",
        destination="ep-dst",
    )
    config = Config(
        ssh_endpoints={"test-server": storage_endpoint},
        volumes={
            "src": src_vol,
            "dst": remote_hl_volume,
        },
        sync_endpoints={
            "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
            "ep-dst": SyncEndpoint(
                slug="ep-dst",
                volume="dst",
                snapshots=SnapshotsConfig(
                    engine="hard-link",
                    retention_rules=retention_rules,
                ),
            ),
        },
        syncs={"test-sync": sync},
    )

    def _run_remote(_vol: object, command: list[str]) -> None:
        ssh_run(storage_endpoint, command)

    create_seed_sentinels(config, remote_exec=_run_remote)

    resolved = resolve_all_endpoints(config)
    return sync, config, resolved


def _do_sync(
    src: Path,
    storage_endpoint: SshEndpoint,
    remote_hl_volume: RemoteVolume,
    retention_rules: RetentionConfig | None = RetentionConfig(last=5),  # noqa: B008 -- immutable
    now: datetime = _T0,
) -> tuple[RsyncSyncConfig, Config, ResolvedEndpoints, str]:
    """
    Rsync, create the snapshot dir named from *now* and update the symlink.

    Returns the config tuple and the snapshot name.
    """
    sync, config, resolved = _make_hl_config(
        str(src),
        remote_hl_volume,
        storage_endpoint,
        retention_rules,
    )
    snapshot_path = create_snapshot_dir(
        sync,
        config,
        now=now,
        platform=sys.platform,
        resolved_endpoints=resolved,
    )
    snapshot = Snapshot.from_path(snapshot_path)

    result = run_rsync(
        sync,
        config,
        dest_suffix=f"snapshots/{snapshot.name}",
        resolved_endpoints=resolved,
    )
    assert result.returncode == 0

    update_latest_symlink(sync, config, snapshot, resolved_endpoints=resolved)

    assert_sentinels_after_sync(
        sync,
        config,
        storage_endpoint,
        dest_suffix=f"snapshots/{snapshot.name}",
    )

    return sync, config, resolved, snapshot.name


class TestHardLinkSnapshots:
    def test_snapshot_dir_created(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_hardlink_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("snapshot me")

        sync, config, resolved = _make_hl_config(
            str(src),
            remote_hardlink_volume,
            storage_endpoint,
        )
        snapshot_path = create_snapshot_dir(
            sync,
            config,
            now=_T0,
            platform=sys.platform,
            resolved_endpoints=resolved,
        )

        check = ssh_exec(storage_endpoint, f"test -d {snapshot_path}")
        assert check.returncode == 0

    def test_rsync_into_snapshot(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_hardlink_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "hello.txt").write_text("hello hard-link")

        sync, config, resolved = _make_hl_config(
            str(src),
            remote_hardlink_volume,
            storage_endpoint,
        )
        snapshot_path = create_snapshot_dir(
            sync,
            config,
            now=_T0,
            platform=sys.platform,
            resolved_endpoints=resolved,
        )
        snapshot = Snapshot.from_path(snapshot_path)

        result = run_rsync(
            sync,
            config,
            dest_suffix=f"snapshots/{snapshot.name}",
            resolved_endpoints=resolved,
        )
        assert result.returncode == 0

        check = ssh_exec(
            storage_endpoint,
            f"cat {snapshot_path}/hello.txt",
        )
        assert check.returncode == 0
        assert check.stdout.strip() == "hello hard-link"

        assert_sentinels_after_sync(
            sync,
            config,
            storage_endpoint,
            dest_suffix=f"snapshots/{snapshot.name}",
        )

    def test_latest_symlink_updated(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_hardlink_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("symlink test")

        sync, config, resolved, snap_name = _do_sync(
            src,
            storage_endpoint,
            remote_hardlink_volume,
        )

        latest = read_latest_symlink(sync, config, resolved_endpoints=resolved)
        assert latest is not None
        assert latest.name == snap_name

        check = ssh_exec(
            storage_endpoint,
            f"cat {REMOTE_BACKUP_PATH}/latest/data.txt",
        )
        assert check.returncode == 0
        assert check.stdout.strip() == "symlink test"

    def test_second_sync_uses_link_dest(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_hardlink_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "file.txt").write_text("v1")

        sync, config, resolved, snap1 = _do_sync(
            src,
            storage_endpoint,
            remote_hardlink_volume,
        )

        snapshot_path = create_snapshot_dir(
            sync,
            config,
            now=_at(1),
            platform=sys.platform,
            resolved_endpoints=resolved,
        )
        snap2 = Snapshot.from_path(snapshot_path)

        result = run_rsync(
            sync,
            config,
            link_dest=f"../{snap1}",
            dest_suffix=f"snapshots/{snap2.name}",
            resolved_endpoints=resolved,
        )
        assert result.returncode == 0

        update_latest_symlink(sync, config, snap2, resolved_endpoints=resolved)

        check = ssh_exec(
            storage_endpoint,
            f"cat {REMOTE_BACKUP_PATH}/snapshots/{snap2.name}/file.txt",
        )
        assert check.returncode == 0
        assert check.stdout.strip() == "v1"

        latest = read_latest_symlink(sync, config, resolved_endpoints=resolved)
        assert latest is not None
        assert latest.name == snap2.name

    def test_incremental_hard_links(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_hardlink_volume: RemoteVolume,
    ) -> None:
        """Unchanged files should be hard-linked between snapshots."""
        src = tmp_path / "src"
        src.mkdir()
        (src / "unchanged.txt").write_text("same content")
        (src / "changed.txt").write_text("v1")

        sync, config, resolved, snap1 = _do_sync(
            src,
            storage_endpoint,
            remote_hardlink_volume,
        )

        (src / "changed.txt").write_text("v2 is different")

        snapshot_path = create_snapshot_dir(
            sync,
            config,
            now=_at(1),
            platform=sys.platform,
            resolved_endpoints=resolved,
        )
        snap2 = Snapshot.from_path(snapshot_path).name
        result = run_rsync(
            sync,
            config,
            link_dest=f"../{snap1}",
            dest_suffix=f"snapshots/{snap2}",
            resolved_endpoints=resolved,
        )
        assert result.returncode == 0

        inode1 = ssh_exec(
            storage_endpoint,
            f"stat -c %i {REMOTE_BACKUP_PATH}/snapshots/{snap1}/unchanged.txt",
        )
        inode2 = ssh_exec(
            storage_endpoint,
            f"stat -c %i {REMOTE_BACKUP_PATH}/snapshots/{snap2}/unchanged.txt",
        )
        assert inode1.stdout.strip() == inode2.stdout.strip()

        check = ssh_exec(
            storage_endpoint,
            f"cat {REMOTE_BACKUP_PATH}/snapshots/{snap2}/changed.txt",
        )
        assert check.stdout.strip() == "v2 is different"

    def test_dry_run_no_symlink_update(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_hardlink_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("dry run")

        sync, config, resolved = _make_hl_config(
            str(src),
            remote_hardlink_volume,
            storage_endpoint,
        )
        snapshot_path = create_snapshot_dir(
            sync,
            config,
            now=_T0,
            platform=sys.platform,
            resolved_endpoints=resolved,
        )
        snapshot = Snapshot.from_path(snapshot_path)

        result = run_rsync(
            sync,
            config,
            dry_run=True,
            dest_suffix=f"snapshots/{snapshot.name}",
            resolved_endpoints=resolved,
        )
        assert result.returncode == 0

        # Symlink should not exist (never updated)
        latest = read_latest_symlink(sync, config, resolved_endpoints=resolved)
        assert latest is None


class TestHardLinkOrphanCleanup:
    def test_orphan_cleaned_up(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_hardlink_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("orphan test")

        sync, config, resolved, snap1 = _do_sync(
            src,
            storage_endpoint,
            remote_hardlink_volume,
        )

        # Simulate a failed sync: create a snapshot dir newer than
        # latest but don't update the symlink
        ssh_exec(
            storage_endpoint,
            (f"mkdir -p {REMOTE_BACKUP_PATH}/snapshots/9999-01-01T00:00:00.000Z"),
        )

        check = ssh_exec(
            storage_endpoint,
            (f"test -d {REMOTE_BACKUP_PATH}/snapshots/9999-01-01T00:00:00.000Z"),
        )
        assert check.returncode == 0

        deleted = cleanup_orphaned_snapshots(sync, config, resolved_endpoints=resolved)
        assert len(deleted) == 1
        assert "9999-01-01T00:00:00.000Z" in deleted[0]

        check = ssh_exec(
            storage_endpoint,
            (f"test -d {REMOTE_BACKUP_PATH}/snapshots/9999-01-01T00:00:00.000Z"),
            check=False,
        )
        assert check.returncode != 0

        check = ssh_exec(
            storage_endpoint,
            f"test -d {REMOTE_BACKUP_PATH}/snapshots/{snap1}",
        )
        assert check.returncode == 0

    def test_nothing_to_clean_before_first_sync(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_hardlink_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()

        sync, config, resolved = _make_hl_config(
            str(src),
            remote_hardlink_volume,
            storage_endpoint,
        )

        # latest -> /dev/null and no snapshot yet: nothing to remove
        ssh_exec(storage_endpoint, f"ln -sfn /dev/null {REMOTE_BACKUP_PATH}/latest")
        deleted = cleanup_orphaned_snapshots(sync, config, resolved_endpoints=resolved)
        assert deleted == []


class TestHardLinkPrune:
    def _create_snapshots(
        self,
        src: Path,
        storage_endpoint: SshEndpoint,
        remote_hl_volume: RemoteVolume,
        count: int,
        retention_rules: RetentionConfig | None = None,
    ) -> tuple[RsyncSyncConfig, Config, ResolvedEndpoints, list[str]]:
        """Create multiple snapshots with distinct timestamps."""
        names: list[str] = []
        sync: RsyncSyncConfig | None = None
        config: Config | None = None
        resolved: ResolvedEndpoints | None = None

        for i in range(count):
            sync, config, resolved, snap_name = _do_sync(
                src,
                storage_endpoint,
                remote_hl_volume,
                retention_rules=retention_rules,
                now=_at(i),
            )
            names.append(snap_name)

        assert sync is not None
        assert config is not None
        assert resolved is not None
        return sync, config, resolved, names

    def test_prune_deletes_oldest(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_hardlink_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("prune test")

        sync, config, resolved, names = self._create_snapshots(
            src,
            storage_endpoint,
            remote_hardlink_volume,
            3,
        )

        deleted = prune_snapshots(
            sync,
            config,
            RetentionConfig(last=1),
            delete_snapshot,
            resolved_endpoints=resolved,
        )
        assert len(deleted) == 2

        remaining = list_snapshots(sync, config, resolved)
        assert len(remaining) == 1
        assert names[-1] == remaining[0].name

    def test_prune_never_deletes_latest(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_hardlink_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("never delete latest")

        sync, config, resolved, names = self._create_snapshots(
            src,
            storage_endpoint,
            remote_hardlink_volume,
            2,
        )

        deleted = prune_snapshots(
            sync,
            config,
            RetentionConfig(last=1),
            delete_snapshot,
            resolved_endpoints=resolved,
        )

        assert len(deleted) == 1
        assert names[0] in deleted[0]

        remaining = list_snapshots(sync, config, resolved)
        assert len(remaining) == 1
        assert names[-1] == remaining[0].name

    def test_prune_dry_run_keeps_all(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_hardlink_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("dry run prune")

        sync, config, resolved, _names = self._create_snapshots(
            src,
            storage_endpoint,
            remote_hardlink_volume,
            3,
        )

        deleted = find_prunable_snapshots(
            sync,
            config,
            RetentionConfig(last=1),
            resolved_endpoints=resolved,
        )
        assert len(deleted) == 2

        remaining = list_snapshots(sync, config, resolved)
        assert len(remaining) == 3

    def test_prune_noop_under_limit(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_hardlink_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("noop prune")

        sync, config, resolved, _ = self._create_snapshots(
            src,
            storage_endpoint,
            remote_hardlink_volume,
            2,
        )

        deleted = prune_snapshots(
            sync,
            config,
            RetentionConfig(last=10),
            delete_snapshot,
            resolved_endpoints=resolved,
        )
        assert deleted == []

        remaining = list_snapshots(sync, config, resolved)
        assert len(remaining) == 2
