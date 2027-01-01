"""What a backup to a local volume must do, whichever snapshot engine it uses."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RetentionConfig,
    RsyncSyncConfig,
    SnapshotsConfig,
    SyncEndpoint,
)
from nbkp.config.protocol import SnapshotEngine
from nbkp.fsprotocol import LATEST_LINK, SNAPSHOTS_DIR
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests._whole_runs import WholeRun, run_nbkp, run_script

T0 = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)

with_nbkp_and_the_script: Callable[..., pytest.MarkDecorator] = pytest.mark.parametrize(
    "run",
    [run_nbkp, run_script],
)
"""Runs a test with each: the script must do as nbkp does."""


def local_config(engine: SnapshotEngine, tmp_path: Path, destination: Path) -> Config:
    """
    Return a sync from ``src`` to snapshots, and one that copies the latest to ``copy``.

    Both are in *tmp_path*. *destination* is on the filesystem the engine needs, which
    keeps the two latest snapshots.
    """
    config = Config(
        volumes={
            "src": LocalVolume(slug="src", path=str(tmp_path / "src")),
            "dst": LocalVolume(slug="dst", path=str(destination)),
            "copy": LocalVolume(slug="copy", path=str(tmp_path / "copy")),
        },
        sync_endpoints={
            "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
            "ep-dst": SyncEndpoint(
                slug="ep-dst",
                volume="dst",
                snapshots=SnapshotsConfig(
                    engine=engine,
                    retention_rules=RetentionConfig(last=2),
                ),
            ),
            "ep-copy": SyncEndpoint(slug="ep-copy", volume="copy"),
        },
        syncs={
            "backup": RsyncSyncConfig(
                slug="backup",
                source="ep-src",
                destination="ep-dst",
            ),
            "copy": RsyncSyncConfig(
                slug="copy",
                source="ep-dst",
                destination="ep-copy",
            ),
        },
    )
    create_seed_sentinels(config)
    return config


def check_each_run_keeps_its_own_version(
    run: WholeRun,
    engine: SnapshotEngine,
    tmp_path: Path,
    destination: Path,
) -> None:
    config = local_config(engine, tmp_path, destination)

    # One more run than `retention-rules` keeps, so that the last one prunes. rsync
    # skips a file of the same size and time, hence the different sizes.
    for day, content in enumerate(["one", "three", "fifteen"]):
        (tmp_path / "src" / "data").write_text(content)
        assert run(config, {}, tmp_path, T0 + timedelta(days=day)) is None

    versions = sorted((destination / SNAPSHOTS_DIR).iterdir())
    assert [(v / "data").read_text() for v in versions] == ["three", "fifteen"]
    assert (destination / LATEST_LINK).resolve() == versions[-1].resolve()
    assert (tmp_path / "copy" / "data").read_text() == "fifteen"
