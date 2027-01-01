"""Integration tests: a destination that refuses the names of snapshots, as NTFS can."""

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    SyncSlug,
    resolve_endpoint_path,
)
from nbkp.fsprotocol import COLON_REFUSING_FILESYSTEMS
from nbkp.preflight import DestinationEndpointErrorKind
from nbkp.preflight.snapshot_checks import probe_snapshot_names_refused
from nbkp.preflight.testkit import check_sync
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests._storage_fixtures import ssh_exec, ssh_run
from tests._whole_runs import WholeRun, run_nbkp, run_script

_NOW = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)


def _config(
    tmp_path: Path,
    volume: RemoteVolume,
    endpoint: SshEndpoint,
    snapshots: SnapshotsConfig | None,
) -> tuple[Config, ResolvedEndpoints]:
    config = Config(
        ssh_endpoints={"test-server": endpoint},
        volumes={
            "src": LocalVolume(slug="src", path=str(tmp_path / "src")),
            "dst": volume,
        },
        sync_endpoints={
            "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
            "ep-dst": SyncEndpoint(slug="ep-dst", volume="dst", snapshots=snapshots),
        },
        syncs={"s": RsyncSyncConfig(slug="s", source="ep-src", destination="ep-dst")},
    )
    create_seed_sentinels(
        config,
        remote_exec=lambda _vol, command: ssh_run(endpoint, command) and None,
    )
    return config, resolve_all_endpoints(config)


def _files(endpoint: SshEndpoint, volume: RemoteVolume) -> list[str]:
    path = resolve_endpoint_path(volume, None)
    return sorted(ssh_exec(endpoint, f"find {path}").stdout.splitlines())


def test_preflight_refuses_it_and_leaves_nothing_behind(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_ntfs_volume: RemoteVolume,
) -> None:
    path = resolve_endpoint_path(remote_ntfs_volume, None)
    filesystem = ssh_exec(storage_endpoint, f"stat -f -c %T {path}").stdout.strip()
    assert filesystem in COLON_REFUSING_FILESYSTEMS
    config, resolved = _config(
        tmp_path,
        remote_ntfs_volume,
        storage_endpoint,
        SnapshotsConfig(engine="hard-link"),
    )
    before = _files(storage_endpoint, remote_ntfs_volume)

    status = check_sync(
        config.syncs[SyncSlug("s")],
        config,
        resolved_endpoints=resolved,
        platform=sys.platform,
    )

    destination = status.destination_endpoint_status
    assert destination is not None
    assert destination.errors == [
        DestinationEndpointErrorKind.VOL_REFUSES_SNAPSHOT_NAMES,
    ]
    assert _files(storage_endpoint, remote_ntfs_volume) == before


def test_the_script_refuses_it_before_any_sync(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_ntfs_volume: RemoteVolume,
) -> None:
    config, resolved = _config(
        tmp_path,
        remote_ntfs_volume,
        storage_endpoint,
        SnapshotsConfig(engine="hard-link"),
    )
    before = _files(storage_endpoint, remote_ntfs_volume)

    failure = run_script(config, resolved, tmp_path, _NOW)

    assert failure is not None
    assert "refuses the colons in the names of snapshots" in failure
    assert _files(storage_endpoint, remote_ntfs_volume) == before


@pytest.mark.parametrize("run", [run_nbkp, run_script])
def test_a_plain_copy_to_it_works(
    run: WholeRun,
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_ntfs_volume: RemoteVolume,
) -> None:
    config, resolved = _config(tmp_path, remote_ntfs_volume, storage_endpoint, None)
    (tmp_path / "src" / "file").write_text("content")

    assert run(config, resolved, tmp_path, _NOW) is None

    path = resolve_endpoint_path(remote_ntfs_volume, None)
    assert ssh_exec(storage_endpoint, f"cat {path}/file").stdout == "content"


def test_a_directory_that_takes_the_names_is_not_refused(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_hardlink_volume: RemoteVolume,
) -> None:
    _, resolved = _config(tmp_path, remote_hardlink_volume, storage_endpoint, None)
    before = _files(storage_endpoint, remote_hardlink_volume)
    path = resolve_endpoint_path(remote_hardlink_volume, None)

    for directory in (path, f"{path}/missing"):
        assert not probe_snapshot_names_refused(
            remote_hardlink_volume,
            directory,
            resolved,
        )

    assert _files(storage_endpoint, remote_hardlink_volume) == before
