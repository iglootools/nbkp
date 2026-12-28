"""Integration tests: backups from and to a Windows drive, in WSL2."""

import stat
import sys
from collections.abc import Generator
from datetime import timedelta
from pathlib import Path

import pytest

from nbkp.config import Config, RsyncOptions, RsyncSyncConfig, SyncSlug
from nbkp.fsprotocol import SNAPSHOTS_DIR
from nbkp.preflight import DestinationEndpointWarningKind, check_all_syncs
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
    with open_windows_directory(permissions=True) as directory:
        yield directory


@pytest.fixture
def directory_without_permissions() -> Generator[Path]:
    with open_windows_directory(permissions=False) as directory:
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


@with_nbkp_and_the_script
def test_without_permissions_snapshots_share_unchanged_files_too(
    run: WholeRun,
    tmp_path: Path,
    directory_without_permissions: Path,
) -> None:
    destination = directory_without_permissions / "dst"
    config = _back_up_twice(run, tmp_path, destination, [])
    assert _latest_two_share_data(destination)
    assert _warnings(config) == [DestinationEndpointWarningKind.PERMISSIONS_IGNORED]


@with_nbkp_and_the_script
def test_perms_in_extra_options_copies_every_file(
    run: WholeRun,
    tmp_path: Path,
    directory_without_permissions: Path,
) -> None:
    destination = directory_without_permissions / "dst"
    config = _back_up_twice(run, tmp_path, destination, ["--perms"])
    assert not _latest_two_share_data(destination)
    assert _warnings(config) == [DestinationEndpointWarningKind.PERMISSIONS_NOT_KEPT]


def test_a_drive_with_permissions_has_no_warning(
    tmp_path: Path,
    windows_directory: Path,
) -> None:
    config = local_config("hard-link", tmp_path, windows_directory / "dst")
    assert _warnings(config) == []


def _back_up_twice(
    run: WholeRun,
    tmp_path: Path,
    destination: Path,
    extra_options: list[str],
) -> Config:
    config = local_config("hard-link", tmp_path, destination)
    sync = config.syncs[SyncSlug("backup")]
    assert isinstance(sync, RsyncSyncConfig)
    options = RsyncOptions(extra_options=extra_options)
    syncs = {"backup": sync.model_copy(update={"rsync_options": options})}
    config = config.model_copy(update={"syncs": syncs})
    (tmp_path / "src" / "data").write_text("same")
    for day in range(2):
        assert run(config, {}, tmp_path, T0 + timedelta(days=day)) is None
    return config


def _latest_two_share_data(destination: Path) -> bool:
    first, second = sorted((destination / SNAPSHOTS_DIR).iterdir())
    return (first / "data").samefile(second / "data")


def _warnings(config: Config) -> list[DestinationEndpointWarningKind]:
    status = check_all_syncs(
        config,
        resolved_endpoints={},
        platform=sys.platform,
    ).sync_statuses[SyncSlug("backup")]
    assert status.destination_endpoint_status is not None
    return status.destination_endpoint_status.warnings
