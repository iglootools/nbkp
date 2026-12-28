"""
Integration tests: the btrfs module on a volume of the machine it runs on.

They exercise its local (subprocess) code path.
"""

import subprocess
from collections.abc import Generator
from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SyncEndpoint,
    SyncSlug,
)
from tests._btrfs_helpers import (
    BtrfsEnv,
    run_test_creates_readonly_snapshot,
    run_test_deletes_subvolume,
    run_test_dry_run_preserves_all,
    run_test_lists_sorted_oldest_first,
    run_test_prunes_oldest_beyond_limit,
)
from tests._runtimes import Capability
from tests.fixtures.config import rsync_sync
from tests.integration_fs.btrfs.volume import open_btrfs_directory

pytestmark = pytest.mark.needs(Capability.LOCAL_BTRFS)


def _make_btrfs_config(
    src_path: str,
    dst_path: str,
) -> tuple[RsyncSyncConfig, Config]:
    src_vol = LocalVolume(slug="src", path=src_path)
    dst_vol = LocalVolume(slug="dst", path=dst_path)
    config = Config(
        volumes={"src": src_vol, "dst": dst_vol},
        sync_endpoints={
            "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
            "ep-dst": SyncEndpoint(
                slug="ep-dst",
                volume="dst",
                snapshots=SnapshotsConfig(engine="btrfs"),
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
    sync = rsync_sync(config, SyncSlug("test-sync"))
    return sync, config


@pytest.fixture
def btrfs_dst() -> Generator[Path]:
    with open_btrfs_directory() as directory:
        yield directory


@pytest.fixture
def btrfs_env_local(tmp_path: Path, btrfs_dst: Path) -> BtrfsEnv:
    """BtrfsEnv backed by a local btrfs mount."""
    src = tmp_path / "src"
    src.mkdir()

    sync, config = _make_btrfs_config(str(src), str(btrfs_dst))

    def _create_staging() -> None:
        subprocess.run(
            ["btrfs", "subvolume", "create", str(btrfs_dst / "staging")],
            check=True,
            capture_output=True,
        )
        (btrfs_dst / "snapshots").mkdir(exist_ok=True)

    def _seed_staging(content: str) -> None:
        (btrfs_dst / "staging" / "data.txt").write_text(content)

    def _check_exists(path: str) -> bool:
        return Path(path).is_dir()

    def _check_readonly(path: str) -> bool:
        result = subprocess.run(
            ["btrfs", "property", "get", path, "ro"],
            capture_output=True,
            text=True,
            check=False,
        )
        return "ro=true" in result.stdout

    return BtrfsEnv(
        sync=sync,
        config=config,
        resolved={},
        create_staging=_create_staging,
        seed_staging=_seed_staging,
        check_exists=_check_exists,
        check_readonly=_check_readonly,
    )


class TestCreateSnapshot:
    def test_creates_readonly_snapshot(self, btrfs_env_local: BtrfsEnv) -> None:
        run_test_creates_readonly_snapshot(btrfs_env_local)


class TestListSnapshots:
    def test_lists_sorted_oldest_first(self, btrfs_env_local: BtrfsEnv) -> None:
        run_test_lists_sorted_oldest_first(btrfs_env_local)


class TestDeleteSnapshot:
    def test_deletes_subvolume(self, btrfs_env_local: BtrfsEnv) -> None:
        run_test_deletes_subvolume(btrfs_env_local)


class TestPruneSnapshots:
    def test_prunes_oldest_beyond_limit(self, btrfs_env_local: BtrfsEnv) -> None:
        run_test_prunes_oldest_beyond_limit(btrfs_env_local)

    def test_dry_run_preserves_all(self, btrfs_env_local: BtrfsEnv) -> None:
        run_test_dry_run_preserves_all(btrfs_env_local)
