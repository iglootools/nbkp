"""Integration tests: local-to-local sync (no Docker needed)."""

import re
from pathlib import Path

from nbkp.config import (
    Config,
    LocalVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SyncEndpoint,
    every_preset,
    system_files_anywhere,
    system_files_at_root,
)
from nbkp.syncengine.rsync.command import run_rsync


def _make_local_config(
    src_path: str,
    dst_path: str,
    src_subdir: str | None = None,
    dst_subdir: str | None = None,
    snapshots: SnapshotsConfig | None = None,
) -> tuple[RsyncSyncConfig, Config]:
    src_vol = LocalVolume(slug="src", path=src_path)
    dst_vol = LocalVolume(slug="dst", path=dst_path)
    ep_src = SyncEndpoint(
        slug="ep-src",
        volume="src",
        subdir=src_subdir,
    )
    ep_dst = SyncEndpoint(
        slug="ep-dst",
        volume="dst",
        subdir=dst_subdir,
        snapshots=snapshots,
    )
    sync = RsyncSyncConfig(
        slug="test-sync",
        source="ep-src",
        destination="ep-dst",
    )
    config = Config(
        volumes={"src": src_vol, "dst": dst_vol},
        sync_endpoints={"ep-src": ep_src, "ep-dst": ep_dst},
        syncs={"test-sync": sync},
    )
    return sync, config


class TestLocalToLocal:
    def test_basic_sync(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()

        (src / "file1.txt").write_text("hello")
        (src / "file2.txt").write_text("world")

        sync, config = _make_local_config(str(src), str(dst))
        result = run_rsync(sync, config, resolved_endpoints={})

        assert result.returncode == 0
        assert (dst / "file1.txt").read_text() == "hello"
        assert (dst / "file2.txt").read_text() == "world"

    def test_incremental_sync(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()

        (src / "file1.txt").write_text("version-one")

        sync, config = _make_local_config(str(src), str(dst))
        run_rsync(sync, config, resolved_endpoints={})
        assert (dst / "file1.txt").read_text() == "version-one"

        # A different size, so rsync's size+mtime quick check sees the change.
        (src / "file1.txt").write_text("version-two-updated")
        result = run_rsync(sync, config, resolved_endpoints={})

        assert result.returncode == 0
        assert (dst / "file1.txt").read_text() == "version-two-updated"

    def test_delete_propagation(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()

        (src / "keep.txt").write_text("keep")
        (src / "remove.txt").write_text("remove")

        sync, config = _make_local_config(str(src), str(dst))
        run_rsync(sync, config, resolved_endpoints={})
        assert (dst / "remove.txt").exists()

        # Propagates only because the rsync args include --delete.
        (src / "remove.txt").unlink()
        result = run_rsync(sync, config, resolved_endpoints={})

        assert result.returncode == 0
        assert (dst / "keep.txt").exists()
        assert not (dst / "remove.txt").exists()

    def test_dry_run_no_copy(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()

        (src / "file.txt").write_text("data")

        sync, config = _make_local_config(str(src), str(dst))
        result = run_rsync(sync, config, dry_run=True, resolved_endpoints={})

        assert result.returncode == 0
        assert not (dst / "file.txt").exists()

    def test_filters_exclude_directory(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        dst = tmp_path / "dst"
        src.mkdir()
        dst.mkdir()

        (src / "keep.txt").write_text("keep")
        excluded = src / "excluded"
        excluded.mkdir()
        (excluded / "cache.tmp").write_text("should not sync")

        sync = RsyncSyncConfig(
            slug="test-sync",
            source="ep-src",
            destination="ep-dst",
            filters=["- excluded/"],
        )
        config = Config(
            volumes={
                "src": LocalVolume(slug="src", path=str(src)),
                "dst": LocalVolume(slug="dst", path=str(dst)),
            },
            sync_endpoints={
                "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
                "ep-dst": SyncEndpoint(slug="ep-dst", volume="dst"),
            },
            syncs={"test-sync": sync},
        )
        result = run_rsync(sync, config, resolved_endpoints={})

        assert result.returncode == 0
        assert (dst / "keep.txt").read_text() == "keep"
        assert not (dst / "excluded").exists()

    def test_subdir(self, tmp_path: Path) -> None:
        src = tmp_path / "src" / "photos"
        dst = tmp_path / "dst" / "photos-backup"
        src.mkdir(parents=True)
        dst.mkdir(parents=True)

        (src / "img.jpg").write_text("jpeg-data")

        sync, config = _make_local_config(
            str(tmp_path / "src"),
            str(tmp_path / "dst"),
            src_subdir="photos",
            dst_subdir="photos-backup",
        )
        result = run_rsync(sync, config, resolved_endpoints={})

        assert result.returncode == 0
        assert (dst / "img.jpg").read_text() == "jpeg-data"

    def test_system_files_stay_on_the_drive_they_are_on(self, tmp_path: Path) -> None:
        src, dst = tmp_path / "src", tmp_path / "dst"
        patterns = system_files_at_root(every_preset())
        for pattern in patterns:
            _write(_path(src, pattern), "source")
            _write(_path(dst, pattern), "destination")
        # As on a Mac, where nobody can read it.
        (src / ".Trashes").chmod(0o000)
        (src / "photos" / ".Trashes").mkdir(parents=True)

        sync, config = _make_local_config(str(src), str(dst))
        result = run_rsync(sync, config, resolved_endpoints={})
        (src / ".Trashes").chmod(0o700)

        assert result.returncode == 0, result.stderr
        for pattern in patterns:
            assert _path(dst, pattern).read_text() == "destination"
        assert (dst / "photos" / ".Trashes").is_dir()

    def test_what_is_left_out_anywhere_keeps_no_directory(self, tmp_path: Path) -> None:
        src, dst = tmp_path / "src", tmp_path / "dst"
        for pattern in system_files_anywhere(every_preset()):
            _write(_path(src / "kept", pattern), "source")
            _write(_path(dst / "gone", pattern), "destination")
        (src / "kept" / "photo").touch()

        sync, config = _make_local_config(str(src), str(dst))
        result = run_rsync(sync, config, resolved_endpoints={})

        assert result.returncode == 0, result.stderr
        assert [p.name for p in (dst / "kept").iterdir()] == ["photo"]
        assert not (dst / "gone").exists()


def _path(directory: Path, pattern: str) -> Path:
    """Return a file that *pattern* names, or one in the directory it names."""
    name = re.sub(r"\[(.).*\]", r"\1", re.sub(r"[*?]", "0", pattern))
    return directory / name / ("a file" if name.endswith("/") else "")


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
