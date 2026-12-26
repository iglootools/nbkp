"""
Integration tests: reflink snapshots on volumes of the machine nbkp runs on.

Each runs in the tests' directory, on a Mac, whose APFS clones files, and on the storage
host's XFS volume. tests/integration_remote/test_reflink.py takes them over SSH.
"""

import os
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterator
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
from nbkp.fsprotocol import LATEST_LINK, REFLINK_FILESYSTEMS, SNAPSHOTS_DIR, STAGING_DIR
from nbkp.policy import Strictness
from nbkp.preflight.snapshot_checks import probe_filesystem_type
from nbkp.sh import ScriptOptions, generate_script
from nbkp.sync import RunOptions, SyncOutcome, SyncResult
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests._runtimes import Capability

_T0 = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)


_XFS_VOLUME = Path("/srv/xfs-backups")


@pytest.fixture(
    params=[
        "tests-directory",
        pytest.param("xfs", marks=pytest.mark.needs(Capability.LOCAL_XFS)),
    ],
)
def base(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Path]:
    """
    Provide a directory whose filesystem clones files.

    Skips the tests where the one of the tests' directory does not (ext4, on CI). The
    XFS volume is there wherever its tests run, so nbkp's preflight refusing it fails
    them.
    """
    if request.param == "xfs":
        with tempfile.TemporaryDirectory(dir=_XFS_VOLUME) as directory:
            yield Path(directory)
        return
    fs_type = probe_filesystem_type(
        LocalVolume(slug="tmp", path=str(tmp_path)),
        {},
        platform=sys.platform,
    )
    if fs_type not in REFLINK_FILESYSTEMS:
        pytest.skip(f"{fs_type} cannot clone files")
    yield tmp_path


@pytest.fixture
def config(base: Path) -> Config:
    config = Config(
        volumes={
            "src": LocalVolume(slug="src", path=str(base / "src")),
            "dst": LocalVolume(slug="dst", path=str(base / "dst")),
        },
        sync_endpoints={
            "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
            "ep-dst": SyncEndpoint(
                slug="ep-dst",
                volume="dst",
                snapshots=SnapshotsConfig(engine="reflink", max_snapshots=2),
            ),
        },
        syncs={"s": RsyncSyncConfig(slug="s", source="ep-src", destination="ep-dst")},
    )
    create_seed_sentinels(config)
    return config


def _run(config: Config, base: Path, *, now: datetime) -> SyncResult:
    outcome = run_backup(
        config,
        RunOptions(
            clock=lambda: now,
            platform=sys.platform,
            resolved_endpoints={},
            strictness=Strictness.IGNORE_NONE,
        ),
        Runtime(environ={"XDG_STATE_HOME": str(base / "state")}),
    )
    assert not outcome.pipeline.has_preflight_errors, outcome.pipeline.preflight
    [result] = outcome.pipeline.results
    return result


def _contents(dst: Path) -> list[str]:
    return [
        (snapshot / "data.txt").read_text()
        for snapshot in sorted((dst / SNAPSHOTS_DIR).iterdir())
    ]


class TestRun:
    def test_each_run_keeps_its_own_version(
        self,
        config: Config,
        base: Path,
    ) -> None:
        src, dst = base / "src", base / "dst"
        # Of different sizes: rsync skips a file of the same size and time.
        for day, content in enumerate(["one", "three", "fifteen"]):
            (src / "data.txt").write_text(content)
            result = _run(config, base, now=_T0 + timedelta(days=day))
            assert (result.outcome, result.warnings) == (SyncOutcome.SUCCESS, ())

        assert _contents(dst) == ["three", "fifteen"]
        assert (dst / LATEST_LINK / "data.txt").read_text() == "fifteen"

    def test_editing_staging_in_place_leaves_the_snapshots_alone(
        self,
        config: Config,
        base: Path,
    ) -> None:
        dst = base / "dst"
        (base / "src" / "data.txt").write_text("before")
        _run(config, base, now=_T0)

        with (dst / STAGING_DIR / "data.txt").open("r+") as f:
            f.write("edited")

        assert _contents(dst) == ["before"]

    def test_attributes_are_kept(self, config: Config, base: Path) -> None:
        folder = base / "src" / "read-only"
        folder.mkdir()
        script = folder / "run.sh"
        script.write_text("echo hi")
        script.chmod(0o750)
        (folder / "link").symlink_to("run.sh")
        folder.chmod(0o555)
        modified = script.stat().st_mtime_ns

        _run(config, base, now=_T0)

        copy = base / "dst" / LATEST_LINK / "read-only"
        assert stat.S_IMODE(copy.stat().st_mode) == 0o555
        assert stat.S_IMODE((copy / "run.sh").stat().st_mode) == 0o750
        assert (copy / "run.sh").stat().st_mtime_ns // 10**9 == modified // 10**9
        assert str((copy / "link").readlink()) == "run.sh"
        for path in (base / "dst").rglob("read-only"):
            path.chmod(0o755)  # so that pytest can delete them
        folder.chmod(0o755)

    def test_a_partial_snapshot_is_cleaned_up_by_the_next_run(
        self,
        config: Config,
        base: Path,
    ) -> None:
        dst = base / "dst"
        (base / "src" / "data.txt").write_text("first")
        _run(config, base, now=_T0)
        partial = dst / SNAPSHOTS_DIR / "2026-03-07T00-00-00.000Z"
        partial.mkdir()

        result = _run(config, base, now=_T0 + timedelta(days=1))

        assert result.outcome == SyncOutcome.SUCCESS
        assert not partial.exists()
        assert _contents(dst) == ["first", "first"]


class TestScript:
    def test_the_script_takes_the_same_snapshot(
        self,
        config: Config,
        base: Path,
    ) -> None:
        (base / "src" / "data.txt").write_text("from the script")
        script = base / "backup.sh"
        script.write_text(
            generate_script(
                config,
                ScriptOptions(platform=sys.platform, config_path="test.yaml"),
                now=_T0,
                resolved_endpoints={},
            ),
        )

        subprocess.run(
            ["bash", str(script)],
            env={**os.environ, "XDG_STATE_HOME": str(base / "state")},
            check=True,
        )

        assert _contents(base / "dst") == ["from the script"]
