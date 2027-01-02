"""Integration tests: runs of nbkp and of the generated script on ZFS."""

import os
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from nbkp.backup.pipeline import run_backup
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import Config, SyncSlug
from nbkp.fsprotocol import SNAPSHOTS_DIR
from nbkp.lockfile import LOCK_FILE
from nbkp.policy import Strictness
from nbkp.preflight import DestinationEndpointErrorKind
from nbkp.preflight.testkit import check_sync
from nbkp.sh import ScriptOptions
from nbkp.sync import RunOptions, SyncOutcome, SyncResult, SyncWarningKind
from tests._runtime import Capability
from tests._scripts import script_of
from tests._whole_runs import run_nbkp
from tests._zfs_helpers import ZfsDestination, ZfsPool
from tests.integration_fs._local_backups import T0, local_config

pytestmark = pytest.mark.needs(Capability.LOCAL_ZFS)


@pytest.fixture
def config(tmp_path: Path, zfs_destination: ZfsDestination) -> Config:
    return local_config("zfs", tmp_path, Path(zfs_destination.path))


def _nbkp(config: Config, tmp_path: Path, now: datetime) -> list[SyncResult]:
    outcome = run_backup(
        config,
        RunOptions(
            clock=lambda: now,
            platform=sys.platform,
            resolved_endpoints={},
            strictness=Strictness.IGNORE_NONE,
        ),
        Runtime(environ={"XDG_STATE_HOME": str(tmp_path / "state")}),
        lock_file=tmp_path / LOCK_FILE,
    )
    assert not outcome.pipeline.has_preflight_errors, outcome.pipeline.preflight
    return list(outcome.pipeline.results)


def _script(
    config: Config,
    tmp_path: Path,
    now: datetime,
) -> subprocess.CompletedProcess[str]:
    script = tmp_path / "backup.sh"
    script.write_text(
        script_of(
            config,
            ScriptOptions(platform=sys.platform, config_path="test.yaml"),
            now=now,
            resolved_endpoints={},
        ),
    )
    return subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "XDG_STATE_HOME": str(tmp_path / "state")},
    )


def test_a_snapshot_in_use_is_kept_with_a_warning(
    config: Config,
    tmp_path: Path,
    zfs_destination: ZfsDestination,
) -> None:
    for day in range(2):
        assert run_nbkp(config, {}, tmp_path, T0 + timedelta(days=day)) is None
    snapshots = Path(zfs_destination.path) / SNAPSHOTS_DIR
    oldest = min(snapshots.iterdir())

    with subprocess.Popen(["sleep", "60"], cwd=oldest) as reader:
        [backup, _] = _nbkp(config, tmp_path, T0 + timedelta(days=2))
        reader.kill()

    assert backup.outcome is SyncOutcome.SUCCESS
    assert [w.kind for w in backup.warnings] == [SyncWarningKind.PRUNE]
    assert oldest.is_dir()


def _show_snapdir(pool: ZfsPool, destination: ZfsDestination) -> None:
    pool.sudo("zfs", "set", "snapdir=visible", destination.dataset)


def _disable_snapdir(pool: ZfsPool, destination: ZfsDestination) -> None:
    pool.sudo("zfs", "set", "snapdir=disabled", destination.dataset)


def _revoke(pool: ZfsPool, destination: ZfsDestination) -> None:
    pool.sudo("zfs", "unallow", "-u", os.environ["USER"], "mount", destination.dataset)


def _replace_with_a_directory(pool: ZfsPool, destination: ZfsDestination) -> None:
    pool.sudo("zfs", "unmount", destination.dataset)
    pool.sudo("chmod", "777", f"{destination.path}/staging")


def _replace_the_link(_pool: ZfsPool, destination: ZfsDestination) -> None:
    snapshots = Path(destination.path) / SNAPSHOTS_DIR
    snapshots.unlink()
    snapshots.mkdir()


@pytest.mark.parametrize(
    ("break_it", "error"),
    [
        (_show_snapdir, DestinationEndpointErrorKind.ZFS_SNAPDIR_NOT_HIDDEN),
        (_disable_snapdir, DestinationEndpointErrorKind.ZFS_SNAPDIR_NOT_HIDDEN),
        (_revoke, DestinationEndpointErrorKind.ZFS_PERMISSIONS_MISSING),
        (
            _replace_with_a_directory,
            DestinationEndpointErrorKind.STAGING_NOT_ZFS_DATASET,
        ),
        (_replace_the_link, DestinationEndpointErrorKind.SNAPSHOTS_NOT_ZFS_LINK),
    ],
)
def test_a_wrong_setup_is_refused(
    break_it: Callable[[ZfsPool, ZfsDestination], None],
    error: DestinationEndpointErrorKind,
    config: Config,
    *,
    tmp_path: Path,
    zfs_pool: ZfsPool,
    zfs_destination: ZfsDestination,
) -> None:
    break_it(zfs_pool, zfs_destination)

    status = check_sync(
        config.syncs[SyncSlug("backup")],
        config,
        resolved_endpoints={},
        platform=sys.platform,
    )

    destination = status.destination_endpoint_status
    assert destination is not None
    assert destination.errors == [error]
    script = _script(config, tmp_path, T0)
    assert script.returncode == 1, script.stderr
    assert "ERROR: " in script.stderr
