"""
Integration tests: a sync fails when its drive is pulled out before all is on it.

rsync succeeds all the same: what it wrote is in memory, and unmounting the volume then
says nothing either. Only a flush, or a btrfs snapshot, finds out.
"""

import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from nbkp.backup.pipeline import run_backup
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.config.protocol.sync_endpoint import SnapshotEngine
from nbkp.policy import Strictness
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sync import RunOptions, SyncFailureKind, SyncOutcome
from nbkp.sync.testkit.seed import create_seed_sentinels
from nbkp.syncengine.rsync.command import run_rsync
from tests._docker_fixtures import ssh_exec, ssh_run

_LOST = "Input/output error"
_GONE = "No such file or directory"


@contextmanager
def _breakable_volume(
    endpoint: SshEndpoint,
    filesystem: str,
) -> Generator[RemoteVolume]:
    ssh_exec(endpoint, f"sudo /breakable-volume.sh create {filesystem}")
    try:
        yield RemoteVolume(
            slug="dst",
            ssh_endpoint=endpoint.slug,
            path="/srv/breakable",
        )
    finally:
        ssh_exec(endpoint, "sudo /breakable-volume.sh remove")


@pytest.mark.parametrize(
    ("filesystem", "engine", "pulled_out", "failure", "reason"),
    [
        ("ext4", None, "break", SyncFailureKind.FLUSH, _LOST),
        ("ext4", None, "unmount", SyncFailureKind.FLUSH, _GONE),
        ("ext4", "hard-link", "break", SyncFailureKind.FLUSH, _LOST),
        ("xfs", "reflink", "break", SyncFailureKind.SNAPSHOT, _LOST),
        ("btrfs", "btrfs", "break", SyncFailureKind.SNAPSHOT, _LOST),
    ],
)
def test_the_sync_fails(
    filesystem: str,
    engine: SnapshotEngine | None,
    pulled_out: str,
    failure: SyncFailureKind,
    reason: str,
    *,
    tmp_path: Path,
    docker_ssh_endpoint: SshEndpoint,
) -> None:
    def pulled_out_after_rsync(
        *args: Any,  # noqa: ANN401 -- passed on
        **kwargs: Any,  # noqa: ANN401 -- passed on
    ) -> subprocess.CompletedProcess[str]:
        result = run_rsync(*args, **kwargs)
        assert result.returncode == 0
        ssh_exec(docker_ssh_endpoint, f"sudo /breakable-volume.sh {pulled_out}")
        return result

    with _breakable_volume(docker_ssh_endpoint, filesystem) as volume:
        config = Config(
            ssh_endpoints={docker_ssh_endpoint.slug: docker_ssh_endpoint},
            volumes={
                "src": LocalVolume(slug="src", path=str(tmp_path / "src")),
                "dst": volume,
            },
            sync_endpoints={
                "src": SyncEndpoint(slug="src", volume="src"),
                "dst": SyncEndpoint(
                    slug="dst",
                    volume="dst",
                    snapshots=(
                        SnapshotsConfig(engine=engine) if engine is not None else None
                    ),
                ),
            },
            syncs={"s": RsyncSyncConfig(slug="s", source="src", destination="dst")},
        )
        create_seed_sentinels(
            config,
            remote_exec=lambda _vol, cmd: ssh_run(docker_ssh_endpoint, cmd) and None,
        )
        (tmp_path / "src" / "file").write_bytes(bytes(1_000_000))

        outcome = run_backup(
            config,
            RunOptions(
                clock=lambda: datetime(2026, 3, 6, 14, 30, tzinfo=UTC),
                platform=sys.platform,
                resolved_endpoints=resolve_all_endpoints(config),
                strictness=Strictness.IGNORE_NONE,
                rsync=pulled_out_after_rsync,
            ),
            Runtime(environ={"XDG_STATE_HOME": str(tmp_path / "state")}),
        )

    assert not outcome.pipeline.has_preflight_errors, outcome.pipeline.preflight
    [result] = outcome.pipeline.results
    assert (result.outcome, result.failure) == (SyncOutcome.FAILED, failure)
    said = result.flush_error or (
        result.snapshot_failure and result.snapshot_failure.stderr
    )
    assert reason in cast("str", said)
