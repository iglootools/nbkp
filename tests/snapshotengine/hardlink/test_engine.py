from datetime import UTC, datetime

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RetentionConfig,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    VolumeSlug,
)
from nbkp.remote.endpoints import ResolvedEndpoint
from nbkp.snapshotengine.common import (
    create_snapshot_timestamp,
)
from nbkp.snapshotengine.errors import SnapshotOp, SnapshotOperationError
from nbkp.snapshotengine.hardlink.engine import create_snapshot_dir
from tests.fakes import FakeCommandRunner, completed
from tests.fixtures.config import two_volume_config

_NOW = datetime(2026, 2, 21, 12, 0, 0, tzinfo=UTC)
_LOCAL_VOL = LocalVolume(slug="dummy", path="/dummy")
_REMOTE_VOL = RemoteVolume(slug="dummy", ssh_endpoint="dummy", path="/dummy")
_TS_LOCAL = create_snapshot_timestamp(_NOW, _LOCAL_VOL, "linux")
_TS_REMOTE = create_snapshot_timestamp(_NOW, _REMOTE_VOL, "linux")


def _local_config() -> tuple[RsyncSyncConfig, Config]:
    return two_volume_config(
        src=LocalVolume(slug="src", path="/src"),
        dst=LocalVolume(slug="dst", path="/dst"),
        dst_snapshots=SnapshotsConfig(
            engine="hard-link",
            retention_rules=RetentionConfig(last=5),
        ),
    )


def _remote_config() -> tuple[
    RsyncSyncConfig,
    Config,
    dict[VolumeSlug, ResolvedEndpoint],
]:
    server = SshEndpoint(slug="nas", host="nas.local", user="backup")
    sync, config = two_volume_config(
        src=LocalVolume(slug="src", path="/src"),
        dst=RemoteVolume(slug="dst", ssh_endpoint="nas", path="/backup"),
        ssh_endpoints=[server],
        dst_snapshots=SnapshotsConfig(
            engine="hard-link",
            retention_rules=RetentionConfig(last=3),
        ),
    )
    resolved = {VolumeSlug("dst"): ResolvedEndpoint(server=server)}
    return sync, config, resolved


class TestCreateSnapshotDir:
    def test_directory_created_when_local(self) -> None:
        sync, config = _local_config()
        runner = FakeCommandRunner()

        path = create_snapshot_dir(
            sync,
            config,
            now=_NOW,
            platform="linux",
            run=runner,
            resolved_endpoints={},
        )

        assert path == f"/dst/snapshots/{_TS_LOCAL.name}"
        assert runner.commands == [["mkdir", "-p", "/dst/snapshots"], ["mkdir", path]]

    def test_directory_created_on_the_volume_when_remote(self) -> None:
        sync, config, resolved = _remote_config()
        runner = FakeCommandRunner()

        path = create_snapshot_dir(
            sync,
            config,
            now=_NOW,
            platform="linux",
            resolved_endpoints=resolved,
            run=runner,
        )

        assert path == f"/backup/snapshots/{_TS_REMOTE.name}"
        assert runner.commands == [
            ["mkdir", "-p", "/backup/snapshots"],
            ["mkdir", path],
        ]
        assert {c.volume.slug for c in runner.calls} == {"dst"}

    def test_failure_raises(self) -> None:
        sync, config = _local_config()
        runner = FakeCommandRunner().on(
            "mkdir",
            returns=completed(1, stderr="permission denied"),
        )

        with pytest.raises(
            SnapshotOperationError,
            check=lambda e: (
                e.op is SnapshotOp.MKDIR and e.stderr == "permission denied"
            ),
        ):
            create_snapshot_dir(
                sync,
                config,
                now=_NOW,
                platform="linux",
                run=runner,
                resolved_endpoints={},
            )
