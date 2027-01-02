"""
Integration tests: a sync fails when its drive is pulled out before all is on it.

rsync succeeds all the same: what it wrote is in memory, and unmounting the volume then
says nothing either. Only a flush, or a btrfs or ZFS snapshot, finds out.
"""

import re
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, assert_never, cast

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
from nbkp.lockfile import LOCK_FILE
from nbkp.policy import Strictness
from nbkp.remote.dispatch import run_on_volume
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.snapshotengine.zfs.bounded import LIMIT_SECONDS
from nbkp.sync import RunOptions, SyncFailureKind, SyncOutcome
from nbkp.sync.testkit.seed import create_seed_sentinels
from nbkp.syncengine.rsync.command import run_rsync
from tests._runtime import Capability
from tests._storage_fixtures import ssh_exec, ssh_run
from tests._whole_runs import ENGINES

_LOST = "Input/output error"
# btrfs and ext4 write by themselves too, and can find out before nbkp does.
_LOST_OR_READ_ONLY = f"{_LOST}|Read-only file system"
_GONE = "No such file or directory"
_SUSPENDED = "pool I/O is currently suspended"
_HUNG = "zfs did not finish in 3 seconds"


def _in_less_time(
    cmd: list[str],
    *args: Any,  # noqa: ANN401 -- passed on
    **kwargs: Any,  # noqa: ANN401 -- passed on
) -> subprocess.CompletedProcess[str]:
    """Run *cmd*, giving a ``zfs`` command three seconds rather than minutes."""
    limit = str(LIMIT_SECONDS)
    shorter = ["3" if arg == limit else arg for arg in cmd]
    return run_on_volume(shorter, *args, **kwargs)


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


def _broken_with(
    engine: SnapshotEngine,
) -> tuple[str, SyncFailureKind, str, tuple[Capability, ...]]:
    """Return a filesystem for *engine*, how its sync fails, and what else it needs."""
    match engine:
        case "hard-link":
            return "ext4", SyncFailureKind.FLUSH, _LOST_OR_READ_ONLY, ()
        case "reflink":
            return "xfs", SyncFailureKind.SNAPSHOT, _LOST, ()
        case "btrfs":
            return "btrfs", SyncFailureKind.SNAPSHOT, _LOST_OR_READ_ONLY, ()
        case "zfs":
            needs = (Capability.REMOTE_ZFS,)
            return "zfs", SyncFailureKind.SNAPSHOT, _SUSPENDED, needs
        case _:
            assert_never(engine)


@pytest.mark.parametrize(
    ("filesystem", "engine", "pulled_out", "failure", "reason"),
    [
        ("ext4", None, "break", SyncFailureKind.FLUSH, _LOST_OR_READ_ONLY),
        ("ext4", None, "unmount", SyncFailureKind.FLUSH, _GONE),
        *(
            pytest.param(
                *(filesystem, engine, "break", failure, reason),
                marks=pytest.mark.needs(*needs),
            )
            for engine in ENGINES
            for filesystem, failure, reason, needs in [_broken_with(engine)]
        ),
        # ZFS has not noticed yet, so the snapshot waits for the drive.
        pytest.param(
            *("zfs", "zfs", "pull", SyncFailureKind.SNAPSHOT, _HUNG),
            marks=pytest.mark.needs(Capability.REMOTE_ZFS),
        ),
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
    storage_endpoint: SshEndpoint,
) -> None:
    def pulled_out_after_rsync(
        *args: Any,  # noqa: ANN401 -- passed on
        **kwargs: Any,  # noqa: ANN401 -- passed on
    ) -> subprocess.CompletedProcess[str]:
        result = run_rsync(*args, **kwargs)
        assert result.returncode == 0
        ssh_exec(storage_endpoint, f"sudo /breakable-volume.sh {pulled_out}")
        return result

    with _breakable_volume(storage_endpoint, filesystem) as volume:
        config = Config(
            ssh_endpoints={storage_endpoint.slug: storage_endpoint},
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
            remote_exec=lambda _vol, cmd: ssh_run(storage_endpoint, cmd) and None,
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
                run_command=_in_less_time,
            ),
            Runtime(environ={"XDG_STATE_HOME": str(tmp_path / "state")}),
            lock_file=tmp_path / LOCK_FILE,
        )

    assert not outcome.pipeline.has_preflight_errors, outcome.pipeline.preflight
    [result] = outcome.pipeline.results
    assert (result.outcome, result.failure) == (SyncOutcome.FAILED, failure)
    said = result.flush_error or (
        result.snapshot_failure and result.snapshot_failure.stderr
    )
    assert re.search(reason, cast("str", said))
