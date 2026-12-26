"""
Integration tests: reflink snapshots, on the filesystem of the tests' directory.

That is APFS on a Mac. Where it cannot clone files, as with ext4 on CI, only the tests
on the storage host's XFS volume run. tests/integration_remote/test_reflink.py takes
snapshots over SSH, on btrfs too.
"""

import stat
import sys
from collections.abc import Generator
from datetime import timedelta
from pathlib import Path

import pytest

from nbkp.config import Config, LocalVolume
from nbkp.fsprotocol import LATEST_LINK, REFLINK_FILESYSTEMS, SNAPSHOTS_DIR, STAGING_DIR
from nbkp.preflight.snapshot_checks import probe_filesystem_type
from tests._runtimes import Capability
from tests._whole_runs import WholeRun, run_nbkp
from tests.integration_fs._local_backups import (
    T0,
    check_each_run_keeps_its_own_version,
    local_config,
    with_nbkp_and_the_script,
)
from tests.integration_fs.reflink.volume import open_xfs_directory

_ON_XFS = pytest.param("xfs", marks=pytest.mark.needs(Capability.LOCAL_XFS))


def _directory_here(tmp_path: Path) -> Path:
    fs_type = probe_filesystem_type(
        LocalVolume(slug="tmp", path=str(tmp_path)),
        {},
        platform=sys.platform,
    )
    if fs_type not in REFLINK_FILESYSTEMS:
        pytest.skip(f"{fs_type} cannot clone files")
    return tmp_path / "dst"


@pytest.fixture(params=["here", _ON_XFS])
def dst(request: pytest.FixtureRequest, tmp_path: Path) -> Generator[Path]:
    if request.param == "here":
        yield _directory_here(tmp_path)
    else:
        with open_xfs_directory() as directory:
            yield directory


@pytest.fixture
def config(tmp_path: Path, dst: Path) -> Config:
    return local_config("reflink", tmp_path, dst)


def _contents(dst: Path) -> list[str]:
    return [
        (snapshot / "data.txt").read_text()
        for snapshot in sorted((dst / SNAPSHOTS_DIR).iterdir())
    ]


@with_nbkp_and_the_script
def test_each_run_keeps_its_own_version_on_a_mac_too(
    run: WholeRun,
    tmp_path: Path,
) -> None:
    """On XFS, tests/integration_fs/test_every_engine.py checks it."""
    dst = _directory_here(tmp_path)
    check_each_run_keeps_its_own_version(run, "reflink", tmp_path, dst)


def test_editing_staging_in_place_leaves_the_snapshots_alone(
    config: Config,
    tmp_path: Path,
    dst: Path,
) -> None:
    (tmp_path / "src" / "data.txt").write_text("before")
    assert run_nbkp(config, {}, tmp_path, T0) is None

    with (dst / STAGING_DIR / "data.txt").open("r+") as f:
        f.write("edited")

    assert _contents(dst) == ["before"]


def test_attributes_are_kept(config: Config, tmp_path: Path, dst: Path) -> None:
    folder = tmp_path / "src" / "read-only"
    folder.mkdir()
    script = folder / "run.sh"
    script.write_text("echo hi")
    script.chmod(0o750)
    (folder / "link").symlink_to("run.sh")
    folder.chmod(0o555)
    modified = script.stat().st_mtime_ns

    assert run_nbkp(config, {}, tmp_path, T0) is None

    copy = dst / LATEST_LINK / "read-only"
    assert stat.S_IMODE(copy.stat().st_mode) == 0o555
    assert stat.S_IMODE((copy / "run.sh").stat().st_mode) == 0o750
    assert (copy / "run.sh").stat().st_mtime_ns // 10**9 == modified // 10**9
    assert str((copy / "link").readlink()) == "run.sh"
    for base in (tmp_path, dst):
        for path in base.rglob("read-only"):
            path.chmod(0o755)  # so that they can be deleted


def test_a_partial_snapshot_is_cleaned_up_by_the_next_run(
    config: Config,
    tmp_path: Path,
    dst: Path,
) -> None:
    (tmp_path / "src" / "data.txt").write_text("first")
    assert run_nbkp(config, {}, tmp_path, T0) is None
    partial = dst / SNAPSHOTS_DIR / "2026-03-07T00-00-00.000Z"
    partial.mkdir()

    assert run_nbkp(config, {}, tmp_path, T0 + timedelta(days=1)) is None

    assert not partial.exists()
    assert _contents(dst) == ["first", "first"]
