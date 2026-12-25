"""Tests for nbkp.snapshotengine.reflink.engine: the clone of staging/."""

from datetime import UTC, datetime

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    Volume,
)
from nbkp.snapshotengine.errors import SnapshotOp, SnapshotOperationError
from nbkp.snapshotengine.reflink.engine import create_snapshot
from tests.fakes import FakeCommandRunner, completed
from tests.fixtures.config import two_volume_config

_NOW = datetime(2026, 2, 21, 12, 0, 0, tzinfo=UTC)
_LOCAL = LocalVolume(slug="dst", path="/dst")
_REMOTE = RemoteVolume(slug="dst", ssh_endpoint="nas", path="/dst")
_SNAPSHOT = "/dst/snapshots/2026-02-21T12:00:00.000Z"
_MACOS_SNAPSHOT = "/dst/snapshots/2026-02-21T12-00-00.000Z"


def _config(dst: Volume) -> tuple[RsyncSyncConfig, Config]:
    return two_volume_config(
        dst=dst,
        ssh_endpoints=[SshEndpoint(slug="nas", host="nas.local")],
        dst_snapshots=SnapshotsConfig(engine="reflink"),
    )


def _create(dst: Volume, platform: str, run: FakeCommandRunner) -> str:
    sync, config = _config(dst)
    return create_snapshot(
        sync,
        config,
        now=_NOW,
        platform=platform,
        resolved_endpoints={},
        run=run,
    )


class TestCreateSnapshot:
    @pytest.mark.parametrize(
        ("dst", "platform"),
        [(_LOCAL, "linux"), (_REMOTE, "linux"), (_REMOTE, "darwin")],
    )
    def test_gnu_cp_clones_or_fails(self, dst: Volume, platform: str) -> None:
        run = FakeCommandRunner()
        assert _create(dst, platform, run) == _SNAPSHOT
        assert run.commands == [
            ["mkdir", _SNAPSHOT],
            ["cp", "-a", "--reflink=always", "/dst/staging/.", f"{_SNAPSHOT}/"],
        ]

    def test_macos_cp_clones_on_a_local_volume(self) -> None:
        run = FakeCommandRunner()
        assert _create(_LOCAL, "darwin", run) == _MACOS_SNAPSHOT
        assert run.commands == [
            ["mkdir", _MACOS_SNAPSHOT],
            ["/bin/cp", "-cpR", "/dst/staging/.", f"{_MACOS_SNAPSHOT}/"],
        ]

    def test_an_existing_snapshot_is_left_alone(self) -> None:
        run = FakeCommandRunner().on(
            "mkdir",
            returns=completed(returncode=1, stderr="File exists"),
        )
        with pytest.raises(
            SnapshotOperationError,
            check=lambda e: e.op is SnapshotOp.MKDIR,
        ):
            _create(_REMOTE, "linux", run)
        assert run.commands == [["mkdir", _SNAPSHOT]]

    def test_a_failed_copy_removes_the_partial_snapshot(self) -> None:
        run = FakeCommandRunner().on(
            "cp",
            returns=completed(returncode=1, stderr="No space left on device\n"),
        )
        with pytest.raises(
            SnapshotOperationError,
            check=lambda e: (
                e.op is SnapshotOp.CREATE and e.stderr == "No space left on device"
            ),
        ):
            _create(_REMOTE, "linux", run)
        assert run.commands[-1] == ["rm", "-rf", _SNAPSHOT]

    def test_a_partial_snapshot_that_stays_is_reported(self) -> None:
        failed = completed(returncode=1, stderr="Input/output error")
        run = FakeCommandRunner().on("cp", returns=failed).on("rm", returns=failed)
        with pytest.raises(SnapshotOperationError) as excinfo:
            _create(_REMOTE, "linux", run)
        assert excinfo.value.stderr == (
            "Input/output error; removing the partial snapshot also failed:"
            " Input/output error"
        )

    def test_a_refusal_repeated_for_each_file_is_cut_short(self) -> None:
        stderr = "\n".join(f"cp: failed to clone 'f{n}'" for n in range(1000))
        run = FakeCommandRunner().on("cp", returns=completed(1, stderr=stderr))
        with pytest.raises(SnapshotOperationError) as excinfo:
            _create(_REMOTE, "linux", run)
        assert excinfo.value.stderr.splitlines()[-2:] == [
            "cp: failed to clone 'f4'",
            "(995 more lines)",
        ]
