"""
Component integration tests: btrfs module on local filesystem.

These tests exercise the local (subprocess) code path of the btrfs
module. They require Linux with btrfs-progs installed and a btrfs
mount point.

When btrfs is unavailable (e.g. on macOS), the tests automatically
run inside a privileged Docker container instead.
"""

import os
import platform
import shutil
import subprocess
from collections.abc import Generator
from pathlib import Path

import docker as dockerlib
import pytest
from docker.types import Mount

from nbkp.config import (
    Config,
    LocalVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SyncEndpoint,
)
from nbkp.remote.testkit.docker import check_docker
from tests.fixtures.config import rsync_sync
from tests.integration_docker._btrfs_helpers import (
    BtrfsEnv,
    run_test_creates_readonly_snapshot,
    run_test_deletes_subvolume,
    run_test_dry_run_preserves_all,
    run_test_lists_sorted_oldest_first,
    run_test_prunes_oldest_beyond_limit,
)

# The btrfs mount point — set by the Docker entrypoint or CI
BTRFS_MOUNT = os.environ.get("NBKP_BTRFS_MOUNT", "/srv/btrfs-backups")

# The volume too, not just the command: GitHub's runner has only the command, and the
# native tests and the container that stands in for them would then all be skipped.
_btrfs_available = (
    platform.system() == "Linux"
    and shutil.which("btrfs") is not None
    and Path(BTRFS_MOUNT).is_dir()
)

_skip_no_btrfs = pytest.mark.skipif(
    not _btrfs_available,
    reason="btrfs not available (runs via Docker proxy)",
)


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
    sync = rsync_sync(config, "test-sync")
    return sync, config


@pytest.fixture
def btrfs_dst() -> Generator[Path]:
    """
    Create a destination directory on the btrfs mount.

    Uses a subdirectory of BTRFS_MOUNT to ensure btrfs ops work.
    """
    dst = Path(BTRFS_MOUNT) / f"test-{os.getpid()}"
    dst.mkdir(exist_ok=True)
    yield dst
    # Cleanup: delete any snapshot subvolumes first
    snaps_dir = dst / "snapshots"
    if snaps_dir.is_dir():
        for snap in sorted(snaps_dir.iterdir()):
            subprocess.run(
                [
                    "btrfs",
                    "property",
                    "set",
                    str(snap),
                    "ro",
                    "false",
                ],
                capture_output=True,
                check=False,
            )
            subprocess.run(
                [
                    "btrfs",
                    "subvolume",
                    "delete",
                    str(snap),
                ],
                capture_output=True,
                check=False,
            )
    staging_sub = dst / "staging"
    if staging_sub.is_dir():
        subprocess.run(
            [
                "btrfs",
                "subvolume",
                "delete",
                str(staging_sub),
            ],
            capture_output=True,
            check=False,
        )
    shutil.rmtree(dst, ignore_errors=True)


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


@_skip_no_btrfs
class TestCreateSnapshot:
    def test_creates_readonly_snapshot(self, btrfs_env_local: BtrfsEnv) -> None:
        run_test_creates_readonly_snapshot(btrfs_env_local)


@_skip_no_btrfs
class TestListSnapshots:
    def test_lists_sorted_oldest_first(self, btrfs_env_local: BtrfsEnv) -> None:
        run_test_lists_sorted_oldest_first(btrfs_env_local)


@_skip_no_btrfs
class TestDeleteSnapshot:
    def test_deletes_subvolume(self, btrfs_env_local: BtrfsEnv) -> None:
        run_test_deletes_subvolume(btrfs_env_local)


@_skip_no_btrfs
class TestPruneSnapshots:
    def test_prunes_oldest_beyond_limit(self, btrfs_env_local: BtrfsEnv) -> None:
        run_test_prunes_oldest_beyond_limit(btrfs_env_local)

    def test_dry_run_preserves_all(self, btrfs_env_local: BtrfsEnv) -> None:
        run_test_dry_run_preserves_all(btrfs_env_local)


_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DOCKERFILE = "nbkp/remote/testkit/dockerbuild/Dockerfile.btrfs-local-test"
_IMAGE_TAG = "nbkp-btrfs-test:latest"


def _git_mounts(root: Path) -> dict[str, dict[str, str]]:
    """
    Return the volume that lets git work in the container when *root* is a worktree.

    uv-dynamic-versioning runs git to version the editable install. A linked worktree's
    .git is a file naming the main checkout's .git directory by its host path, outside
    the bind mount of *root*, so it is mounted too, read-only, at that same path.
    """
    common_dir = Path(
        subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip(),
    )
    if common_dir.is_relative_to(root):
        return {}
    return {str(common_dir): {"bind": str(common_dir), "mode": "ro"}}


@pytest.mark.skipif(
    _btrfs_available,
    reason="btrfs available locally, running tests directly",
)
class TestBtrfsLocalViaDocker:
    """
    Proxy: re-run the native tests in a privileged Docker container.

    Only when btrfs is not available locally. Without Docker either, it fails rather
    than skips, so that a run never passes without the btrfs tests running somewhere.
    """

    @pytest.mark.slow
    def test_all_pass_in_docker(self) -> None:
        check_docker()
        # The docker CLI, not the SDK, whose legacy builder neither sets TARGETARCH
        # nor supports `ADD --checksum`, both of which the Dockerfile's uv stages use.
        subprocess.run(
            ["docker", "build", "--quiet", "-f", _DOCKERFILE, "-t", _IMAGE_TAG, "."],
            cwd=_PROJECT_ROOT,
            check=True,
            stdout=subprocess.DEVNULL,
        )

        client = dockerlib.from_env()
        container = client.containers.run(
            _IMAGE_TAG,
            # `uv run --frozen`, not a mise task: the image has no mise. Do not
            # "harmonize" it with the host-side tasks.
            # See "The local btrfs container" in docs/guidelines/testing.md.
            command=[
                "uv",
                "run",
                "--frozen",
                "pytest",
                "tests/integration_docker/test_btrfs_local.py",
                "-v",
                "-k",
                "not ViaDocker",
                # The checkout is mounted at /app, and root would own the cache there.
                "-p",
                "no:cacheprovider",
            ],
            volumes={
                str(_PROJECT_ROOT): {
                    "bind": "/app",
                    "mode": "rw",
                },
                **_git_mounts(_PROJECT_ROOT),
            },
            # Hides the host's .venv, a second guard after UV_PROJECT_ENVIRONMENT.
            # See "The local btrfs container" in docs/guidelines/testing.md.
            mounts=[Mount(target="/app/.venv", source=None, type="volume")],
            # The venv environment variables are set in Dockerfile.btrfs-local-test,
            # so they travel with the image.
            working_dir="/app",
            privileged=True,
            detach=True,
        )
        try:
            result = container.wait(timeout=300)
            logs = container.logs().decode()
            exit_code = result["StatusCode"]
        finally:
            container.remove(force=True, v=True)

        assert exit_code == 0, f"Tests failed inside Docker:\n{logs}"
