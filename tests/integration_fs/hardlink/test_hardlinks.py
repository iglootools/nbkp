"""Integration tests: hard-link snapshots on local filesystem."""

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RetentionConfig,
    RsyncSyncConfig,
    SnapshotsConfig,
    SyncEndpoint,
    VolumeSlug,
)
from nbkp.fsprotocol import Snapshot
from nbkp.snapshotengine.common import (
    create_snapshot_timestamp,
    find_prunable_snapshots,
    list_snapshots,
    prune_snapshots,
    update_latest_symlink,
)
from nbkp.snapshotengine.directories import (
    cleanup_orphaned_snapshots,
    delete_snapshot,
)
from nbkp.snapshotengine.errors import SnapshotOp, SnapshotOperationError
from nbkp.snapshotengine.hardlink.engine import create_snapshot_dir
from nbkp.syncengine.rsync.command import run_rsync


def _make_config(
    src_path: str,
    dst_path: str,
    retention_rules: RetentionConfig | None = RetentionConfig(last=5),  # noqa: B008 -- immutable
) -> tuple[RsyncSyncConfig, Config]:
    """Build local hard-link config with sentinels."""
    src_vol = LocalVolume(slug="src", path=src_path)
    dst_vol = LocalVolume(slug="dst", path=dst_path)
    sync = RsyncSyncConfig(
        slug="test-sync",
        source="ep-src",
        destination="ep-dst",
    )
    config = Config(
        volumes={"src": src_vol, "dst": dst_vol},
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

    Path(src_path, ".nbkp-vol").touch()
    Path(src_path, ".nbkp-src").touch()
    Path(dst_path, ".nbkp-vol").touch()
    Path(dst_path, ".nbkp-dst").touch()

    return sync, config


def _do_sync(
    src: Path,
    dst: Path,
    retention_rules: RetentionConfig | None = RetentionConfig(last=5),  # noqa: B008 -- immutable
    now: datetime | None = None,
) -> tuple[RsyncSyncConfig, Config, str]:
    """
    Create snapshot dir + rsync + update symlink.

    Returns (sync, config, snapshot_name).
    """
    sync, config = _make_config(str(src), str(dst), retention_rules)
    snapshot_path = create_snapshot_dir(
        sync,
        config,
        now=now or datetime.now(UTC),
        platform=sys.platform,
        resolved_endpoints={},
    )
    snapshot = Snapshot.from_path(snapshot_path)

    result = run_rsync(
        sync,
        config,
        dest_suffix=f"snapshots/{snapshot.name}",
        resolved_endpoints={},
    )
    assert result.returncode == 0

    update_latest_symlink(sync, config, snapshot, resolved_endpoints={})
    return sync, config, snapshot.name


class TestCreateSnapshotDir:
    def test_creates_timestamped_directory(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        (src / "data.txt").write_text("hello")

        sync, config = _make_config(str(src), str(dst))
        snapshot_path = create_snapshot_dir(
            sync,
            config,
            now=datetime.now(UTC),
            platform=sys.platform,
            resolved_endpoints={},
        )

        assert Path(snapshot_path).is_dir()
        assert "/snapshots/" in snapshot_path

    def test_creates_snapshots_parent(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()

        sync, config = _make_config(str(src), str(dst))
        snapshot_path = create_snapshot_dir(
            sync,
            config,
            now=datetime.now(UTC),
            platform=sys.platform,
            resolved_endpoints={},
        )

        snapshots_dir = Path(snapshot_path).parent
        assert snapshots_dir.name == "snapshots"
        assert snapshots_dir.is_dir()

    def test_existing_snapshot_dir_is_not_reused(self, tmp_path: Path) -> None:
        """A name collision fails instead of writing into a snapshot."""
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        (src / "data.txt").write_text("first")
        now = datetime(2026, 2, 1, tzinfo=UTC)
        sync, config, name = _do_sync(src, dst, now=now)

        with pytest.raises(SnapshotOperationError) as exc:
            create_snapshot_dir(
                sync,
                config,
                now=now,
                platform=sys.platform,
                resolved_endpoints={},
            )

        assert exc.value.op is SnapshotOp.MKDIR
        assert (dst / "snapshots" / name / "data.txt").read_text() == "first"


class TestCleanupOrphanedSnapshots:
    def test_removes_orphaned_dirs(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        (src / "data.txt").write_text("orphan test")

        sync, config, _snap_name = _do_sync(src, dst)

        # Create an orphaned snapshot (newer than latest)
        dst_vol = config.volumes[VolumeSlug("dst")]
        orphan_snapshot = create_snapshot_timestamp(
            datetime(9999, 1, 1, tzinfo=UTC),
            dst_vol,
            sys.platform,
        )
        orphan = Path(str(dst)) / "snapshots" / orphan_snapshot.name
        orphan.mkdir(parents=True)

        deleted = cleanup_orphaned_snapshots(sync, config, resolved_endpoints={})
        assert len(deleted) == 1
        assert orphan_snapshot.name in deleted[0]
        assert not orphan.exists()

    def test_preserves_latest_target(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        (src / "data.txt").write_text("keep latest")

        sync, config, snap_name = _do_sync(src, dst)

        cleanup_orphaned_snapshots(sync, config, resolved_endpoints={})
        snap_dir = Path(str(dst)) / "snapshots" / snap_name
        assert snap_dir.exists()

    def test_noop_when_no_sync_completed_yet(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        (dst / "latest").symlink_to("/dev/null")

        sync, config = _make_config(str(src), str(dst))

        deleted = cleanup_orphaned_snapshots(sync, config, resolved_endpoints={})
        assert deleted == []


class TestDeleteSnapshot:
    def test_deletes_snapshot_directory(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()

        dst_vol = LocalVolume(slug="dst", path=str(dst))
        snap = create_snapshot_timestamp(
            datetime(2024, 1, 1, tzinfo=UTC),
            dst_vol,
            sys.platform,
        )
        snap_dir = dst / "snapshots" / snap.name
        snap_dir.mkdir(parents=True)
        (snap_dir / "file.txt").write_text("delete me")

        delete_snapshot(str(snap_dir), dst_vol, {})
        assert not snap_dir.exists()


class TestPruneSnapshots:
    def _create_snapshots(
        self,
        src: Path,
        dst: Path,
        count: int,
        retention_rules: RetentionConfig | None = None,
    ) -> tuple[RsyncSyncConfig, Config, list[str]]:
        """Create multiple snapshots with distinct timestamps."""
        names: list[str] = []
        sync: RsyncSyncConfig | None = None
        config: Config | None = None

        for i in range(count):
            now = datetime(2024, 1, 1 + i, tzinfo=UTC)
            sync, config, snap_name = _do_sync(
                src,
                dst,
                retention_rules=retention_rules,
                now=now,
            )
            names.append(snap_name)

        assert sync is not None
        assert config is not None
        return sync, config, names

    def test_prunes_oldest_beyond_limit(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        (src / "data.txt").write_text("prune test")

        sync, config, names = self._create_snapshots(
            src,
            dst,
            5,
            retention_rules=RetentionConfig(last=3),
        )

        deleted = prune_snapshots(
            sync,
            config,
            RetentionConfig(last=3),
            delete_snapshot,
            resolved_endpoints={},
        )
        assert len(deleted) == 2

        remaining = list_snapshots(sync, config, resolved_endpoints={})
        assert len(remaining) == 3
        for snap in remaining:
            assert snap.name not in [names[0], names[1]]

    def test_never_deletes_latest_target(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        (src / "data.txt").write_text("keep latest")

        sync, config, names = self._create_snapshots(src, dst, 3)

        deleted = prune_snapshots(
            sync,
            config,
            RetentionConfig(last=1),
            delete_snapshot,
            resolved_endpoints={},
        )
        assert len(deleted) == 2

        remaining = list_snapshots(sync, config, resolved_endpoints={})
        assert len(remaining) == 1
        assert names[-1] == remaining[0].name

    def test_finding_the_prunable_snapshots_deletes_nothing(
        self,
        tmp_path: Path,
    ) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        (src / "data.txt").write_text("dry run prune")

        sync, config, _names = self._create_snapshots(src, dst, 4)

        deleted = find_prunable_snapshots(
            sync,
            config,
            RetentionConfig(last=2),
            resolved_endpoints={},
        )
        assert len(deleted) == 2

        remaining = list_snapshots(sync, config, resolved_endpoints={})
        assert len(remaining) == 4

    def test_noop_under_limit(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        (src / "data.txt").write_text("noop")

        sync, config, _names = self._create_snapshots(src, dst, 2)

        deleted = prune_snapshots(
            sync,
            config,
            RetentionConfig(last=10),
            delete_snapshot,
            resolved_endpoints={},
        )
        assert deleted == []

        remaining = list_snapshots(sync, config, resolved_endpoints={})
        assert len(remaining) == 2


class TestNonSnapshotEntries:
    """Directories that only resemble snapshot names are left alone."""

    _LOOKALIKES = ("2026-01-01T00", "2026-03-07T09:00:00")

    def _setup(self, tmp_path: Path) -> tuple[RsyncSyncConfig, Config, list[str], Path]:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        (src / "data.txt").write_text("lookalikes")
        names = [
            _do_sync(src, dst, now=datetime(2026, 2, day, tzinfo=UTC))[2]
            for day in (1, 2, 3)
        ]
        sync, config = _make_config(str(src), str(dst))
        for name in self._LOOKALIKES:
            (dst / "snapshots" / name).mkdir()
        return sync, config, names, dst / "snapshots"

    def test_prune_keeps_them(self, tmp_path: Path) -> None:
        sync, config, names, snapshots = self._setup(tmp_path)

        deleted = prune_snapshots(
            sync,
            config,
            RetentionConfig(last=2),
            delete_snapshot,
            resolved_endpoints={},
        )

        assert [Path(p).name for p in deleted] == [names[0]]
        for name in self._LOOKALIKES:
            assert (snapshots / name).is_dir()

    def test_orphan_cleanup_keeps_them(self, tmp_path: Path) -> None:
        sync, config, _names, snapshots = self._setup(tmp_path)

        assert cleanup_orphaned_snapshots(sync, config, resolved_endpoints={}) == []
        for name in self._LOOKALIKES:
            assert (snapshots / name).is_dir()


class TestHardLinkIncremental:
    def test_unchanged_files_share_inodes(self, tmp_path: Path) -> None:
        """Unchanged files should be hard-linked between snapshots."""
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()
        (src / "unchanged.txt").write_text("same content")
        (src / "changed.txt").write_text("v1")
        (src / ".nbkp-vol").touch()
        (src / ".nbkp-src").touch()
        (dst / ".nbkp-vol").touch()
        (dst / ".nbkp-dst").touch()

        sync, config = _make_config(str(src), str(dst))

        now1 = datetime(2024, 1, 1, tzinfo=UTC)
        snap1_path = create_snapshot_dir(
            sync,
            config,
            now=now1,
            platform=sys.platform,
            resolved_endpoints={},
        )
        snap1 = Snapshot.from_path(snap1_path)
        result = run_rsync(
            sync,
            config,
            dest_suffix=f"snapshots/{snap1.name}",
            resolved_endpoints={},
        )
        assert result.returncode == 0
        update_latest_symlink(sync, config, snap1, resolved_endpoints={})

        (src / "changed.txt").write_text("v2 is different")

        now2 = datetime(2024, 1, 2, tzinfo=UTC)
        snap2_path = create_snapshot_dir(
            sync,
            config,
            now=now2,
            platform=sys.platform,
            resolved_endpoints={},
        )
        snap2 = Snapshot.from_path(snap2_path)
        result = run_rsync(
            sync,
            config,
            link_dest=f"../{snap1.name}",
            dest_suffix=f"snapshots/{snap2.name}",
            resolved_endpoints={},
        )
        assert result.returncode == 0

        inode1 = Path(f"{snap1_path}/unchanged.txt").stat().st_ino
        inode2 = Path(f"{snap2_path}/unchanged.txt").stat().st_ino
        assert inode1 == inode2

        content = Path(f"{snap2_path}/changed.txt").read_text(encoding="utf-8")
        assert content == "v2 is different"
