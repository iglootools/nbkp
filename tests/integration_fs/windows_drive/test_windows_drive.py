"""Integration tests: backups from and to a Windows drive, in WSL2."""

import stat
from collections.abc import Generator
from datetime import timedelta
from pathlib import Path

import pytest

from nbkp.fsprotocol import SNAPSHOTS_DIR
from tests._runtimes import Capability
from tests._whole_runs import WholeRun
from tests.integration_fs._local_backups import (
    T0,
    check_each_run_keeps_its_own_version,
    local_config,
    with_nbkp_and_the_script,
)
from tests.integration_fs.windows_drive.volume import open_windows_directory

pytestmark = pytest.mark.needs(Capability.LOCAL_WINDOWS_DRIVE)


@pytest.fixture
def windows_directory() -> Generator[Path]:
    with open_windows_directory() as directory:
        yield directory


@with_nbkp_and_the_script
def test_each_run_backs_up_a_windows_drive(
    run: WholeRun,
    tmp_path: Path,
    windows_directory: Path,
) -> None:
    check_each_run_keeps_its_own_version(
        run,
        "hard-link",
        windows_directory,
        tmp_path / "dst",
    )


@with_nbkp_and_the_script
def test_each_run_keeps_its_own_version_on_a_windows_drive(
    run: WholeRun,
    tmp_path: Path,
    windows_directory: Path,
) -> None:
    check_each_run_keeps_its_own_version(
        run,
        "hard-link",
        tmp_path,
        windows_directory / "dst",
    )


@with_nbkp_and_the_script
def test_snapshots_on_a_windows_drive_share_unchanged_files(
    run: WholeRun,
    tmp_path: Path,
    windows_directory: Path,
) -> None:
    """Fails on a drive without permissions, where rsync takes each file as changed."""
    destination = windows_directory / "dst"
    config = local_config("hard-link", tmp_path, destination)
    data = tmp_path / "src" / "data"
    data.write_text("same")
    data.chmod(0o640)

    for day in range(2):
        assert run(config, {}, tmp_path, T0 + timedelta(days=day)) is None

    first, second = (
        (snapshot / "data").stat()
        for snapshot in sorted((destination / SNAPSHOTS_DIR).iterdir())
    )
    assert first.st_ino == second.st_ino
    assert stat.S_IMODE(second.st_mode) == 0o640
