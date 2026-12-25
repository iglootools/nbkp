"""Integration tests: a destination that fills up keeps the backups it already has."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.config.protocol import SnapshotEngine
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests._docker_fixtures import ssh_exec, ssh_run
from tests.integration_docker._whole_runs import WholeRun, run_nbkp, run_script

_T0 = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)
_MIB = 1024 * 1024

# btrfs frees the space of deleted snapshots, here of earlier tests, in the background.
# It takes up to 30 s, or a second or two on this volume, mounted with commit=1.
_WAIT_FOR_ROOM = """
for _ in $(seq 300); do
    [ "$(df -BM --output=avail . | tail -1 | tr -dc 0-9)" -ge 100 ] && exit 0
    sleep 0.2
done
exit 1
"""


@pytest.mark.slow
@pytest.mark.parametrize(
    ("volume", "engine", "run"),
    [
        ("remote_xfs_no_reflink_volume", "hard-link", run_nbkp),
        ("remote_xfs_volume", "reflink", run_nbkp),
        ("remote_btrfs_volume", "btrfs", run_nbkp),
        ("remote_xfs_no_reflink_volume", "hard-link", run_script),
        ("remote_btrfs_volume", "btrfs", run_script),
    ],
)
def test_the_last_backup_stays_and_the_next_one_works(
    volume: str,
    engine: SnapshotEngine,
    run: WholeRun,
    *,
    request: pytest.FixtureRequest,
    tmp_path: Path,
    docker_ssh_endpoint: SshEndpoint,
) -> None:
    destination = cast("RemoteVolume", request.getfixturevalue(volume))
    config = Config(
        ssh_endpoints={"test-server": docker_ssh_endpoint},
        volumes={
            "src": LocalVolume(slug="src", path=str(tmp_path / "src")),
            "dst": destination,
        },
        sync_endpoints={
            "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
            "ep-dst": SyncEndpoint(
                slug="ep-dst",
                volume="dst",
                snapshots=SnapshotsConfig(engine=engine, max_snapshots=3),
            ),
        },
        syncs={"s": RsyncSyncConfig(slug="s", source="ep-src", destination="ep-dst")},
    )
    create_seed_sentinels(
        config,
        remote_exec=lambda _vol, command: (
            ssh_run(docker_ssh_endpoint, command) and None
        ),
    )
    resolved = resolve_all_endpoints(config)

    def backup(day: int) -> str | None:
        return run(config, resolved, tmp_path, _T0 + timedelta(days=day))

    def on_destination(script: str) -> str:
        return ssh_exec(
            docker_ssh_endpoint,
            f"set -e; cd {destination.path}; {script}",
        ).stdout

    def backups() -> str:
        return on_destination(
            "readlink latest; ls snapshots; ls latest/; cat latest/small",
        )

    small, big = tmp_path / "src" / "small", tmp_path / "src" / "big"
    small.write_text("one")
    on_destination(_WAIT_FOR_ROOM)
    assert backup(day=0) is None
    before = backups()

    # Larger than the volume, not sized to the space left, which can still grow.
    size = on_destination("df -B1 --output=size . | tail -1")
    small.write_text("three")
    big.touch()
    os.truncate(big, int(size) + _MIB)

    failure = backup(day=1)

    assert failure is not None
    assert "No space left on device" in failure
    assert backups() == before

    big.write_bytes(os.urandom(40 * _MIB))

    assert backup(day=2) is None
    assert on_destination("cat snapshots/*/small; stat -c %s latest/big") == (
        f"onethree{40 * _MIB}\n"
    )
