"""Integration tests: runs of nbkp and of the generated script on ZFS."""

import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nbkp.backup.pipeline import run_backup
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import (
    Config,
    LocalVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SyncEndpoint,
)
from nbkp.fsprotocol import SNAPSHOTS_DIR
from nbkp.policy import Strictness
from nbkp.preflight import DestinationEndpointErrorKind
from nbkp.preflight.testkit import check_sync
from nbkp.sh import ScriptOptions, generate_script
from nbkp.sync import RunOptions, SyncOutcome, SyncResult, SyncWarningKind
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests.integration_zfs.conftest import ZfsDestination, sudo

_T0 = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)


@pytest.fixture
def config(tmp_path: Path, zfs_destination: ZfsDestination) -> Config:
    """Return a sync into ZFS snapshots, and one that copies the latest of them."""
    config = Config(
        volumes={
            "src": LocalVolume(slug="src", path=str(tmp_path / "src")),
            "zfs": LocalVolume(slug="zfs", path=str(zfs_destination.path)),
            "copy": LocalVolume(slug="copy", path=str(tmp_path / "copy")),
        },
        sync_endpoints={
            "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
            "ep-zfs": SyncEndpoint(
                slug="ep-zfs",
                volume="zfs",
                snapshots=SnapshotsConfig(engine="zfs", max_snapshots=2),
            ),
            "ep-copy": SyncEndpoint(slug="ep-copy", volume="copy"),
        },
        syncs={
            "backup": RsyncSyncConfig(
                slug="backup",
                source="ep-src",
                destination="ep-zfs",
            ),
            "copy": RsyncSyncConfig(
                slug="copy",
                source="ep-zfs",
                destination="ep-copy",
            ),
        },
    )
    create_seed_sentinels(config)
    return config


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
        generate_script(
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


def _run_nbkp(config: Config, tmp_path: Path, now: datetime) -> None:
    results = _nbkp(config, tmp_path, now)
    assert [(r.outcome, r.warnings) for r in results] == [(SyncOutcome.SUCCESS, ())] * 2


def _run_script(config: Config, tmp_path: Path, now: datetime) -> None:
    result = _script(config, tmp_path, now)
    assert result.returncode == 0, result.stderr
    assert "WARN" not in result.stderr
    # The script names snapshots by the second: the next run must not take this one's.
    time.sleep(1)


@pytest.mark.parametrize("run", [_run_nbkp, _run_script])
def test_each_run_keeps_its_own_version(
    run: Callable[[Config, Path, datetime], None],
    config: Config,
    tmp_path: Path,
    zfs_destination: ZfsDestination,
) -> None:
    # One more run than max-snapshots keeps, so that the last one prunes. rsync skips
    # a file of the same size and time, hence the different sizes.
    for day, content in enumerate(["one", "three", "fifteen"]):
        (tmp_path / "src" / "data").write_text(content)
        run(config, tmp_path, _T0 + timedelta(days=day))

    root = zfs_destination.path
    versions = sorted((root / SNAPSHOTS_DIR).iterdir())
    assert [(v / "data").read_text() for v in versions] == ["three", "fifteen"]
    assert (root / "latest").resolve() == versions[-1].resolve()
    assert (tmp_path / "copy" / "data").read_text() == "fifteen"


def test_a_snapshot_in_use_is_kept_with_a_warning(
    config: Config,
    tmp_path: Path,
    zfs_destination: ZfsDestination,
) -> None:
    for day in range(2):
        _run_nbkp(config, tmp_path, _T0 + timedelta(days=day))
    snapshots = zfs_destination.path / SNAPSHOTS_DIR
    oldest = min(snapshots.iterdir())

    with subprocess.Popen(["sleep", "60"], cwd=oldest) as reader:
        [backup, _] = _nbkp(config, tmp_path, _T0 + timedelta(days=2))
        reader.kill()

    assert backup.outcome is SyncOutcome.SUCCESS
    assert [w.kind for w in backup.warnings] == [SyncWarningKind.PRUNE]
    assert oldest.is_dir()


def _show_snapdir(destination: ZfsDestination) -> None:
    sudo("zfs", "set", "snapdir=visible", destination.dataset)


def _disable_snapdir(destination: ZfsDestination) -> None:
    # `zfs get` lists the values each property takes, in the error for naming none.
    usage = subprocess.run(["zfs", "get"], capture_output=True, text=True, check=False)
    if "disabled | hidden | visible" not in usage.stderr:
        pytest.skip("this ZFS has no snapdir=disabled")
    sudo("zfs", "set", "snapdir=disabled", destination.dataset)


def _revoke(destination: ZfsDestination) -> None:
    sudo("zfs", "unallow", "-u", os.environ["USER"], "mount", destination.dataset)


def _replace_with_a_directory(destination: ZfsDestination) -> None:
    sudo("zfs", "unmount", destination.dataset)
    sudo("chmod", "777", str(destination.path / "staging"))


def _replace_the_link(destination: ZfsDestination) -> None:
    (destination.path / SNAPSHOTS_DIR).unlink()
    (destination.path / SNAPSHOTS_DIR).mkdir()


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
    break_it: Callable[[ZfsDestination], None],
    error: DestinationEndpointErrorKind,
    config: Config,
    tmp_path: Path,
    zfs_destination: ZfsDestination,
) -> None:
    break_it(zfs_destination)

    status = check_sync(
        config.syncs["backup"],
        config,
        resolved_endpoints={},
        platform=sys.platform,
    )

    destination = status.destination_endpoint_status
    assert destination is not None
    assert destination.errors == [error]
    script = _script(config, tmp_path, _T0)
    assert script.returncode == 1, script.stderr
    assert "ERROR: " in script.stderr
