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
from nbkp.snapshotengine.btrfs.engine import (
    create_snapshot,
    delete_snapshot,
)
from nbkp.snapshotengine.common import (
    create_snapshot_timestamp,
    find_prunable_snapshots,
    prune_snapshots,
)
from nbkp.snapshotengine.errors import SnapshotOp, SnapshotOperationError
from tests.fakes import FakeCommandRunner, completed
from tests.fixtures.config import two_volume_config


def _local_config() -> tuple[Config, RsyncSyncConfig]:
    sync, config = two_volume_config(
        dst_subdir="backup",
        dst_snapshots=SnapshotsConfig(engine="btrfs"),
    )
    return config, sync


def _remote_config() -> tuple[Config, RsyncSyncConfig]:
    sync, config = two_volume_config(
        dst=RemoteVolume(
            slug="dst",
            ssh_endpoint="nas-server",
            path="/backup",
        ),
        ssh_endpoints=[
            SshEndpoint(
                slug="nas-server",
                host="nas.local",
                user="admin",
            ),
        ],
        dst_subdir="data",
        dst_snapshots=SnapshotsConfig(engine="btrfs"),
    )
    return config, sync


def _local_config_spaces() -> tuple[Config, RsyncSyncConfig]:
    sync, config = two_volume_config(
        src=LocalVolume(slug="src", path="/mnt/my src"),
        dst=LocalVolume(slug="dst", path="/mnt/my dst"),
        dst_subdir="my backup",
        dst_snapshots=SnapshotsConfig(engine="btrfs"),
    )
    return config, sync


def _remote_config_spaces() -> tuple[Config, RsyncSyncConfig]:
    sync, config = two_volume_config(
        src=LocalVolume(slug="src", path="/mnt/my src"),
        dst=RemoteVolume(
            slug="dst",
            ssh_endpoint="nas-server",
            path="/my backup",
        ),
        ssh_endpoints=[
            SshEndpoint(
                slug="nas-server",
                host="nas.local",
                user="admin",
            ),
        ],
        dst_subdir="my data",
        dst_snapshots=SnapshotsConfig(engine="btrfs"),
    )
    return config, sync


_NOW = datetime(2024, 1, 15, 12, 0, 0, 0, tzinfo=UTC)
_DENIED = completed(1, stderr="permission denied")
_THREE = (
    "2024-01-01T00:00:00.000Z\n2024-01-02T00:00:00.000Z\n2024-01-03T00:00:00.000Z\n"
)


class TestCreateSnapshot:
    def test_snapshot_taken_read_only_from_staging_when_local(self) -> None:
        config, sync = _local_config()
        runner = FakeCommandRunner()

        expected_ts = create_snapshot_timestamp(
            _NOW,
            config.volumes[VolumeSlug("dst")],
            "linux",
        )
        path = create_snapshot(
            sync,
            config,
            now=_NOW,
            platform="linux",
            run=runner,
            resolved_endpoints={},
        )

        assert path == f"/mnt/dst/backup/snapshots/{expected_ts.name}"
        assert runner.commands == [
            [
                "btrfs",
                "subvolume",
                "snapshot",
                "-r",
                "/mnt/dst/backup/staging",
                f"/mnt/dst/backup/snapshots/{expected_ts.name}",
            ],
        ]
        assert runner.calls[0].volume == config.volumes[VolumeSlug("dst")]

    def test_raises_create_error_when_btrfs_fails(self) -> None:
        config, sync = _local_config()
        runner = FakeCommandRunner().on("btrfs", returns=_DENIED)

        with pytest.raises(
            SnapshotOperationError,
            check=lambda e: e.op is SnapshotOp.CREATE,
        ):
            create_snapshot(
                sync,
                config,
                now=_NOW,
                platform="linux",
                run=runner,
                resolved_endpoints={},
            )

    def test_snapshot_taken_on_the_volume_when_remote(self) -> None:
        config, sync = _remote_config()
        runner = FakeCommandRunner()

        path = create_snapshot(
            sync,
            config,
            now=_NOW,
            platform="linux",
            run=runner,
            resolved_endpoints={},
        )

        assert path == "/backup/data/snapshots/2024-01-15T12:00:00.000Z"
        assert runner.commands == [
            [
                "btrfs",
                "subvolume",
                "snapshot",
                "-r",
                "/backup/data/staging",
                "/backup/data/snapshots/2024-01-15T12:00:00.000Z",
            ],
        ]
        assert runner.calls[0].volume == config.volumes[VolumeSlug("dst")]

    def test_local_paths_with_spaces(self) -> None:
        config, sync = _local_config_spaces()
        runner = FakeCommandRunner()

        expected_ts = create_snapshot_timestamp(
            _NOW,
            config.volumes[VolumeSlug("dst")],
            "linux",
        )
        path = create_snapshot(
            sync,
            config,
            now=_NOW,
            platform="linux",
            run=runner,
            resolved_endpoints={},
        )

        assert path == f"/mnt/my dst/my backup/snapshots/{expected_ts.name}"
        assert runner.commands == [
            [
                "btrfs",
                "subvolume",
                "snapshot",
                "-r",
                "/mnt/my dst/my backup/staging",
                f"/mnt/my dst/my backup/snapshots/{expected_ts.name}",
            ],
        ]

    def test_remote_paths_with_spaces(self) -> None:
        config, sync = _remote_config_spaces()
        runner = FakeCommandRunner()

        path = create_snapshot(
            sync,
            config,
            now=_NOW,
            platform="linux",
            run=runner,
            resolved_endpoints={},
        )

        assert path == "/my backup/my data/snapshots/2024-01-15T12:00:00.000Z"
        assert runner.commands == [
            [
                "btrfs",
                "subvolume",
                "snapshot",
                "-r",
                "/my backup/my data/staging",
                "/my backup/my data/snapshots/2024-01-15T12:00:00.000Z",
            ],
        ]


class TestDeleteSnapshot:
    _PATH = "/mnt/dst/backup/snapshots/2024-01-01T00:00:00.000Z"

    def test_makes_writable_then_deletes(self) -> None:
        config, _ = _local_config()
        runner = FakeCommandRunner()

        delete_snapshot(self._PATH, config.volumes[VolumeSlug("dst")], {}, run=runner)

        assert runner.commands == [
            ["btrfs", "property", "set", self._PATH, "ro", "false"],
            ["btrfs", "subvolume", "delete", self._PATH],
        ]

    def test_failure_on_property_set(self) -> None:
        config, _ = _local_config()
        runner = FakeCommandRunner().on("btrfs", "property", returns=_DENIED)

        with pytest.raises(
            SnapshotOperationError,
            check=lambda e: e.op is SnapshotOp.MAKE_WRITABLE,
        ):
            delete_snapshot(
                self._PATH,
                config.volumes[VolumeSlug("dst")],
                {},
                run=runner,
            )
        assert runner.commands_starting_with("btrfs", "subvolume") == []

    def test_failed_delete_makes_the_snapshot_read_only_again(self) -> None:
        config, _ = _local_config()
        runner = FakeCommandRunner().on("btrfs", "subvolume", returns=_DENIED)

        with pytest.raises(
            SnapshotOperationError,
            check=lambda e: (
                e.op is SnapshotOp.DELETE
                and e.stderr
                == "permission denied; the snapshot was made read-only again"
            ),
        ):
            delete_snapshot(
                self._PATH,
                config.volumes[VolumeSlug("dst")],
                {},
                run=runner,
            )
        assert runner.commands == [
            ["btrfs", "property", "set", self._PATH, "ro", "false"],
            ["btrfs", "subvolume", "delete", self._PATH],
            ["btrfs", "property", "set", self._PATH, "ro", "true"],
        ]

    def test_failed_delete_reports_a_snapshot_left_writable(self) -> None:
        config, _ = _local_config()
        runner = (
            FakeCommandRunner()
            .on("btrfs", "subvolume", returns=_DENIED)
            .on(
                "btrfs",
                "property",
                returns=[completed(), completed(1, stderr="read-only filesystem")],
            )
        )

        with pytest.raises(
            SnapshotOperationError,
            check=lambda e: (
                e.op is SnapshotOp.DELETE
                and e.stderr.endswith("so it is left writable: read-only filesystem")
            ),
        ):
            delete_snapshot(
                self._PATH,
                config.volumes[VolumeSlug("dst")],
                {},
                run=runner,
            )

    def test_connection_lost_while_restoring_keeps_the_delete_error(self) -> None:
        config, _ = _local_config()
        runner = (
            FakeCommandRunner()
            .on("btrfs", "subvolume", returns=_DENIED)
            .on(
                "btrfs",
                "property",
                returns=[completed(), ConnectionResetError("connection reset")],
            )
        )

        with pytest.raises(
            SnapshotOperationError,
            check=lambda e: (
                e.op is SnapshotOp.DELETE
                and e.stderr.startswith("permission denied;")
                and e.stderr.endswith("left writable: connection reset")
            ),
        ):
            delete_snapshot(
                self._PATH,
                config.volumes[VolumeSlug("dst")],
                {},
                run=runner,
            )


def _listing(stdout: str, latest: str | None = None) -> FakeCommandRunner:
    """Script a remote destination listing *stdout*, with ``latest`` → *latest*."""
    readlink = (
        completed(0, f"snapshots/{latest}\n") if latest is not None else completed(1)
    )
    return (
        FakeCommandRunner()
        .on("ls", returns=completed(0, stdout))
        .on("readlink", returns=readlink)
        .on("test", "-L", returns=completed(1))
    )


def _deleted(runner: FakeCommandRunner) -> list[str]:
    return [
        c[-1] for c in runner.commands_starting_with("btrfs", "subvolume", "delete")
    ]


class TestPruneSnapshots:
    def test_prunes_oldest(self) -> None:
        config, sync = _remote_config()
        runner = _listing(_THREE)

        deleted = prune_snapshots(
            sync,
            config,
            RetentionConfig(last=1),
            delete_snapshot,
            run=runner,
            resolved_endpoints={},
        )

        assert deleted == [
            "/backup/data/snapshots/2024-01-01T00:00:00.000Z",
            "/backup/data/snapshots/2024-01-02T00:00:00.000Z",
        ]
        assert _deleted(runner) == deleted

    def test_nothing_to_prune(self) -> None:
        config, sync = _remote_config()
        runner = _listing(_THREE)

        deleted = prune_snapshots(
            sync,
            config,
            RetentionConfig(last=5),
            delete_snapshot,
            run=runner,
            resolved_endpoints={},
        )

        assert deleted == []
        assert runner.commands == [["ls", "/backup/data/snapshots"]]

    def test_finding_the_prunable_snapshots_deletes_nothing(self) -> None:
        config, sync = _remote_config()
        runner = _listing(_THREE)

        deleted = find_prunable_snapshots(
            sync,
            config,
            retention_rules=RetentionConfig(last=1),
            run=runner,
            resolved_endpoints={},
        )

        assert deleted == [
            "/backup/data/snapshots/2024-01-01T00:00:00.000Z",
            "/backup/data/snapshots/2024-01-02T00:00:00.000Z",
        ]
        assert runner.commands_starting_with("btrfs") == []

    def test_protects_latest_snapshot(self) -> None:
        """
        The snapshot that latest points to must not be pruned.

        Nor the one newer than it, left by a failed sync, which is not counted.
        """
        config, sync = _remote_config()
        runner = _listing(_THREE, latest="2024-01-02T00:00:00.000Z")

        deleted = prune_snapshots(
            sync,
            config,
            RetentionConfig(last=1),
            delete_snapshot,
            run=runner,
            resolved_endpoints={},
        )

        # Counted: 20240101 and 20240102 (latest), so excess=1.
        assert deleted == ["/backup/data/snapshots/2024-01-01T00:00:00.000Z"]
        assert _deleted(runner) == deleted

    def test_does_not_count_snapshots_newer_than_latest(self) -> None:
        """Counted, they would each cost a complete snapshot its place."""
        config, sync = _remote_config()
        runner = _listing(_THREE, latest="2024-01-02T00:00:00.000Z")

        deleted = prune_snapshots(
            sync,
            config,
            RetentionConfig(last=2),
            delete_snapshot,
            run=runner,
            resolved_endpoints={},
        )

        assert deleted == []
        assert _deleted(runner) == []
