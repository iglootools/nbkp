"""Integration tests: ZFS snapshots on the storage host."""

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RetentionConfig,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.preflight import DestinationEndpointErrorKind
from nbkp.preflight.testkit import check_sync
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests._runtimes import Capability
from tests._storage_fixtures import ssh_exec, ssh_run
from tests._whole_runs import WholeRun, run_nbkp, run_script
from tests._zfs_helpers import ZfsDestination, ZfsPool

pytestmark = pytest.mark.needs(Capability.REMOTE_ZFS)

_T0 = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)


@pytest.fixture
def config(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_zfs_volume: RemoteVolume,
) -> Config:
    config = Config(
        ssh_endpoints={"test-server": storage_endpoint},
        volumes={
            "src": LocalVolume(slug="src", path=str(tmp_path / "src")),
            "zfs": remote_zfs_volume,
        },
        sync_endpoints={
            "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
            "ep-zfs": SyncEndpoint(
                slug="ep-zfs",
                volume="zfs",
                snapshots=SnapshotsConfig(
                    engine="zfs",
                    retention_rules=RetentionConfig(last=2),
                ),
            ),
        },
        syncs={"s": RsyncSyncConfig(slug="s", source="ep-src", destination="ep-zfs")},
    )
    create_seed_sentinels(
        config,
        remote_exec=lambda _vol, command: ssh_run(storage_endpoint, command),
    )
    return config


@pytest.fixture
def resolved(config: Config) -> ResolvedEndpoints:
    return resolve_all_endpoints(config)


@pytest.mark.slow
@pytest.mark.parametrize("run", [run_nbkp, run_script])
def test_each_run_keeps_its_own_version(
    run: WholeRun,
    config: Config,
    resolved: ResolvedEndpoints,
    *,
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    zfs_destination: ZfsDestination,
) -> None:
    # One more run than `retention-rules` keeps, so that the last one prunes. rsync
    # skips a file of the same size and time, hence the different sizes.
    for day, content in enumerate(["one", "three", "fifteen"]):
        (tmp_path / "src" / "data").write_text(content)
        assert run(config, resolved, tmp_path, _T0 + timedelta(days=day)) is None

    versions = ssh_exec(
        storage_endpoint,
        f"cd {zfs_destination.path} && cat snapshots/*/data latest/data",
    )
    assert versions.stdout == "threefifteenfifteen"


def test_missing_permissions_are_refused(
    config: Config,
    resolved: ResolvedEndpoints,
    storage_endpoint: SshEndpoint,
    zfs_pool: ZfsPool,
    zfs_destination: ZfsDestination,
) -> None:
    user = str(storage_endpoint.user)
    zfs_pool.sudo("zfs", "unallow", "-u", user, "mount", zfs_destination.dataset)

    status = check_sync(
        config.syncs[SyncSlug("s")],
        config,
        resolved_endpoints=resolved,
        platform=sys.platform,
    )

    destination = status.destination_endpoint_status
    assert destination is not None
    assert destination.errors == [DestinationEndpointErrorKind.ZFS_PERMISSIONS_MISSING]
