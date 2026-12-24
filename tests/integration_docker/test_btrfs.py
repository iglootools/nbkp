"""
Integration tests: btrfs module via remote Docker container.

Includes both component-level tests (direct btrfs operations) and
sync-flow tests (rsync into staging → snapshot → verify).
"""

import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from nbkp.config import (
    BtrfsSnapshotConfig,
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.fsprotocol import Snapshot
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.docker import REMOTE_BTRFS_PATH
from nbkp.snapshotengine.btrfs.engine import (
    create_snapshot,
    delete_snapshot,
)
from nbkp.snapshotengine.common import (
    find_prunable_snapshots,
    list_snapshots,
    prune_oldest_snapshots,
    update_latest_symlink,
)
from nbkp.sync.testkit.seed import create_seed_sentinels
from nbkp.syncengine.rsync.command import run_rsync
from tests._docker_fixtures import assert_sentinels_after_sync, ssh_exec, ssh_run
from tests.fixtures.config import rsync_sync
from tests.integration_docker._btrfs_helpers import (
    BtrfsEnv,
    run_test_creates_readonly_snapshot,
    run_test_deletes_subvolume,
    run_test_dry_run_preserves_all,
    run_test_lists_sorted_oldest_first,
    run_test_prunes_oldest_beyond_limit,
)


def _make_btrfs_config(
    src_path: str,
    remote_btrfs_volume: RemoteVolume,
    docker_ssh_endpoint: SshEndpoint,
) -> tuple[RsyncSyncConfig, Config, ResolvedEndpoints]:
    """Build btrfs config and prepare remote destination."""
    src_vol = LocalVolume(slug="src", path=src_path)
    config = Config(
        ssh_endpoints={"test-server": docker_ssh_endpoint},
        volumes={"src": src_vol, "dst": remote_btrfs_volume},
        sync_endpoints={
            "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
            "ep-dst": SyncEndpoint(
                slug="ep-dst",
                volume="dst",
                btrfs_snapshots=BtrfsSnapshotConfig(enabled=True),
            ),
        },
        syncs={
            "test-sync": RsyncSyncConfig(
                slug="test-sync",
                source="ep-src",
                destination="ep-dst",
            ),
        },
    )
    sync = rsync_sync(config, "test-sync")

    resolved = resolve_all_endpoints(config)
    return sync, config, resolved


@pytest.fixture
def btrfs_env_remote(
    tmp_path: Path,
    docker_ssh_endpoint: SshEndpoint,
    remote_btrfs_volume: RemoteVolume,
) -> BtrfsEnv:
    """BtrfsEnv backed by the Docker SSH container."""
    sync, config, resolved = _make_btrfs_config(
        str(tmp_path),
        remote_btrfs_volume,
        docker_ssh_endpoint,
    )

    def _create_staging() -> None:
        ssh_exec(
            docker_ssh_endpoint,
            f"btrfs subvolume create {REMOTE_BTRFS_PATH}/staging",
        )
        ssh_exec(
            docker_ssh_endpoint,
            f"mkdir -p {REMOTE_BTRFS_PATH}/snapshots",
        )

    def _seed_staging(content: str) -> None:
        ssh_exec(
            docker_ssh_endpoint,
            f"echo '{content}' > {REMOTE_BTRFS_PATH}/staging/data.txt",
        )

    def _check_exists(path: str) -> bool:
        return (
            ssh_exec(docker_ssh_endpoint, f"test -d {path}", check=False).returncode
            == 0
        )

    def _check_readonly(path: str) -> bool:
        result = ssh_exec(
            docker_ssh_endpoint,
            f"btrfs property get {path} ro",
            check=False,
        )
        return "ro=true" in result.stdout

    return BtrfsEnv(
        sync=sync,
        config=config,
        resolved=resolved,
        create_staging=_create_staging,
        seed_staging=_seed_staging,
        check_exists=_check_exists,
        check_readonly=_check_readonly,
    )


class TestCreateSnapshot:
    def test_creates_readonly_snapshot(self, btrfs_env_remote: BtrfsEnv) -> None:
        run_test_creates_readonly_snapshot(btrfs_env_remote)


class TestListSnapshots:
    def test_lists_sorted_oldest_first(self, btrfs_env_remote: BtrfsEnv) -> None:
        run_test_lists_sorted_oldest_first(btrfs_env_remote)


class TestDeleteSnapshot:
    def test_deletes_subvolume(self, btrfs_env_remote: BtrfsEnv) -> None:
        run_test_deletes_subvolume(btrfs_env_remote)


class TestPruneSnapshots:
    def test_prunes_oldest_beyond_limit(self, btrfs_env_remote: BtrfsEnv) -> None:
        run_test_prunes_oldest_beyond_limit(btrfs_env_remote)

    def test_dry_run_preserves_all(self, btrfs_env_remote: BtrfsEnv) -> None:
        run_test_dry_run_preserves_all(btrfs_env_remote)


def _make_btrfs_sync_config(
    src_path: str,
    remote_btrfs_volume: RemoteVolume,
    docker_ssh_endpoint: SshEndpoint,
) -> tuple[RsyncSyncConfig, Config, ResolvedEndpoints]:
    """Build btrfs config with seed sentinels for sync-flow tests."""
    src_vol = LocalVolume(slug="src", path=src_path)
    sync = RsyncSyncConfig(
        slug="test-sync",
        source="ep-src",
        destination="ep-dst",
    )
    config = Config(
        ssh_endpoints={"test-server": docker_ssh_endpoint},
        volumes={
            "src": src_vol,
            "dst": remote_btrfs_volume,
        },
        sync_endpoints={
            "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
            "ep-dst": SyncEndpoint(
                slug="ep-dst",
                volume="dst",
                btrfs_snapshots=BtrfsSnapshotConfig(enabled=True),
            ),
        },
        syncs={"test-sync": sync},
    )

    def _run_remote(_vol: object, command: list[str]) -> None:
        ssh_run(docker_ssh_endpoint, command)

    create_seed_sentinels(config, remote_exec=_run_remote)

    resolved = resolve_all_endpoints(config)
    return sync, config, resolved


class TestBtrfsSnapshots:
    def test_snapshot_created(
        self,
        tmp_path: Path,
        docker_ssh_endpoint: SshEndpoint,
        remote_btrfs_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("snapshot me")

        sync, config, resolved = _make_btrfs_sync_config(
            str(src),
            remote_btrfs_volume,
            docker_ssh_endpoint,
        )

        result = run_rsync(
            sync,
            config,
            resolved_endpoints=resolved,
            dest_suffix="staging",
        )
        assert result.returncode == 0

        snapshot_path = create_snapshot(
            sync,
            config,
            now=datetime.now(UTC),
            platform=sys.platform,
            resolved_endpoints=resolved,
        )

        check = ssh_exec(docker_ssh_endpoint, f"test -d {snapshot_path}")
        assert check.returncode == 0

        snapshot = Snapshot.from_path(snapshot_path)
        update_latest_symlink(sync, config, snapshot, resolved_endpoints=resolved)

        link = ssh_exec(
            docker_ssh_endpoint,
            f"readlink {REMOTE_BTRFS_PATH}/latest",
        )
        assert f"snapshots/{snapshot.name}" in link.stdout

        assert_sentinels_after_sync(
            sync,
            config,
            docker_ssh_endpoint,
            dest_suffix="staging",
        )

    def test_snapshot_readonly(
        self,
        tmp_path: Path,
        docker_ssh_endpoint: SshEndpoint,
        remote_btrfs_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("readonly test")

        sync, config, resolved = _make_btrfs_sync_config(
            str(src),
            remote_btrfs_volume,
            docker_ssh_endpoint,
        )
        run_rsync(sync, config, resolved_endpoints=resolved, dest_suffix="staging")
        snapshot_path = create_snapshot(
            sync,
            config,
            now=datetime.now(UTC),
            platform=sys.platform,
            resolved_endpoints=resolved,
        )

        check = ssh_exec(
            docker_ssh_endpoint,
            f"btrfs property get {snapshot_path} ro",
        )
        assert check.returncode == 0
        assert "ro=true" in check.stdout

    def test_second_sync_link_dest(
        self,
        tmp_path: Path,
        docker_ssh_endpoint: SshEndpoint,
        remote_btrfs_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "file.txt").write_text("v1")

        sync, config, resolved = _make_btrfs_sync_config(
            str(src),
            remote_btrfs_volume,
            docker_ssh_endpoint,
        )

        run_rsync(sync, config, resolved_endpoints=resolved, dest_suffix="staging")
        first_snap_path = create_snapshot(
            sync,
            config,
            now=datetime.now(UTC),
            platform=sys.platform,
            resolved_endpoints=resolved,
        )
        first_snapshot = Snapshot.from_path(first_snap_path)
        update_latest_symlink(sync, config, first_snapshot, resolved_endpoints=resolved)

        # Small delay to ensure distinct timestamp
        time.sleep(0.1)

        # Second sync should use link-dest from first snapshot
        latest_snap = list_snapshots(sync, config, resolved)[-1]

        link_dest = f"../snapshots/{latest_snap.name}"
        result = run_rsync(
            sync,
            config,
            link_dest=link_dest,
            resolved_endpoints=resolved,
            dest_suffix="staging",
        )
        assert result.returncode == 0

        snapshot_path = create_snapshot(
            sync,
            config,
            now=datetime.now(UTC),
            platform=sys.platform,
            resolved_endpoints=resolved,
        )
        check = ssh_exec(docker_ssh_endpoint, f"test -d {snapshot_path}")
        assert check.returncode == 0

        snapshot = Snapshot.from_path(snapshot_path)
        update_latest_symlink(sync, config, snapshot, resolved_endpoints=resolved)

        link = ssh_exec(
            docker_ssh_endpoint,
            f"readlink {REMOTE_BTRFS_PATH}/latest",
        )
        assert f"snapshots/{snapshot.name}" in link.stdout

        assert_sentinels_after_sync(
            sync,
            config,
            docker_ssh_endpoint,
            dest_suffix="staging",
        )

    def test_dry_run_no_snapshot(
        self,
        tmp_path: Path,
        docker_ssh_endpoint: SshEndpoint,
        remote_btrfs_volume: RemoteVolume,
    ) -> None:
        before = ssh_exec(
            docker_ssh_endpoint,
            f"ls {REMOTE_BTRFS_PATH}/snapshots 2>/dev/null || true",
        )
        count_before = len([s for s in before.stdout.strip().split("\n") if s.strip()])

        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("dry run")

        sync, config, resolved = _make_btrfs_sync_config(
            str(src),
            remote_btrfs_volume,
            docker_ssh_endpoint,
        )

        result = run_rsync(
            sync,
            config,
            dry_run=True,
            resolved_endpoints=resolved,
            dest_suffix="staging",
        )
        assert result.returncode == 0

        after = ssh_exec(
            docker_ssh_endpoint,
            f"ls {REMOTE_BTRFS_PATH}/snapshots 2>/dev/null || true",
        )
        count_after = len([s for s in after.stdout.strip().split("\n") if s.strip()])
        assert count_after == count_before


class TestPruneBtrfsSnapshotsViaSyncFlow:
    def _create_snapshots(
        self,
        sync: RsyncSyncConfig,
        config: Config,
        resolved: ResolvedEndpoints,
        count: int,
    ) -> list[str]:
        """Create multiple snapshots with latest symlink updates."""
        paths: list[str] = []
        for _ in range(count):
            path = create_snapshot(
                sync,
                config,
                now=datetime.now(UTC),
                platform=sys.platform,
                resolved_endpoints=resolved,
            )
            snapshot = Snapshot.from_path(path)
            update_latest_symlink(sync, config, snapshot, resolved_endpoints=resolved)
            paths.append(path)
            time.sleep(0.1)  # distinct timestamps
        return paths

    def test_prune_deletes_oldest_snapshots(
        self,
        tmp_path: Path,
        docker_ssh_endpoint: SshEndpoint,
        remote_btrfs_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("prune test")

        sync, config, resolved = _make_btrfs_sync_config(
            str(src),
            remote_btrfs_volume,
            docker_ssh_endpoint,
        )
        run_rsync(sync, config, resolved_endpoints=resolved, dest_suffix="staging")

        self._create_snapshots(sync, config, resolved, 3)

        deleted = prune_oldest_snapshots(
            sync,
            config,
            1,
            delete_snapshot,
            resolved_endpoints=resolved,
        )
        assert len(deleted) == 2

        remaining = list_snapshots(
            sync,
            config,
            resolved_endpoints=resolved,
        )
        assert len(remaining) == 1

    def test_prune_dry_run_keeps_all(
        self,
        tmp_path: Path,
        docker_ssh_endpoint: SshEndpoint,
        remote_btrfs_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("dry run prune")

        sync, config, resolved = _make_btrfs_sync_config(
            str(src),
            remote_btrfs_volume,
            docker_ssh_endpoint,
        )
        run_rsync(sync, config, resolved_endpoints=resolved, dest_suffix="staging")

        self._create_snapshots(sync, config, resolved, 3)

        deleted = find_prunable_snapshots(
            sync,
            config,
            max_snapshots=1,
            resolved_endpoints=resolved,
        )
        assert len(deleted) == 2

        remaining = list_snapshots(
            sync,
            config,
            resolved_endpoints=resolved,
        )
        assert len(remaining) == 3

    def test_prune_noop_when_under_limit(
        self,
        tmp_path: Path,
        docker_ssh_endpoint: SshEndpoint,
        remote_btrfs_volume: RemoteVolume,
    ) -> None:
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.txt").write_text("noop prune")

        sync, config, resolved = _make_btrfs_sync_config(
            str(src),
            remote_btrfs_volume,
            docker_ssh_endpoint,
        )
        run_rsync(sync, config, resolved_endpoints=resolved, dest_suffix="staging")

        self._create_snapshots(sync, config, resolved, 2)

        deleted = prune_oldest_snapshots(
            sync,
            config,
            5,
            delete_snapshot,
            resolved_endpoints=resolved,
        )
        assert deleted == []

        remaining = list_snapshots(
            sync,
            config,
            resolved_endpoints=resolved,
        )
        assert len(remaining) == 2
