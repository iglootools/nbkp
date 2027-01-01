"""Integration tests: a destination that fills up keeps the backups it already has."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import assert_never, cast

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
)
from nbkp.config.protocol import SnapshotEngine
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests._runtimes import Capability
from tests._storage_fixtures import ssh_exec, ssh_run
from tests._whole_runs import ENGINES, WholeRun, run_nbkp, run_script

_T0 = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)
_MIB = 1024 * 1024

# btrfs frees the space of deleted snapshots, here of earlier tests, in the background.
# It takes up to 30 s, or a second or two on this volume, mounted with commit=1.
# ZFS takes a few seconds too.
_WAIT_FOR_ROOM = """
for _ in $(seq 300); do
    [ "$(df -BM --output=avail . | tail -1 | tr -dc 0-9)" -ge 100 ] && exit 0
    sleep 0.2
done
exit 1
"""


def _volume_for(engine: SnapshotEngine) -> tuple[str, tuple[Capability, ...]]:
    """Return the fixture of a volume for *engine*, and what else it needs."""
    match engine:
        case "hard-link":
            return "remote_xfs_no_reflink_volume", ()
        case "reflink":
            return "remote_xfs_volume", ()
        case "btrfs":
            return "remote_btrfs_volume", ()
        case "zfs":
            return "remote_zfs_volume", (Capability.REMOTE_ZFS,)
        case _:
            assert_never(engine)


@pytest.mark.slow
@pytest.mark.parametrize("run", [run_nbkp, run_script])
@pytest.mark.parametrize(
    "engine",
    [
        pytest.param(engine, marks=pytest.mark.needs(*_volume_for(engine)[1]))
        for engine in ENGINES
    ],
)
def test_the_last_backup_stays_and_the_next_one_works(
    engine: SnapshotEngine,
    run: WholeRun,
    *,
    request: pytest.FixtureRequest,
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
) -> None:
    destination = cast("RemoteVolume", request.getfixturevalue(_volume_for(engine)[0]))
    config = Config(
        ssh_endpoints={"test-server": storage_endpoint},
        volumes={
            "src": LocalVolume(slug="src", path=str(tmp_path / "src")),
            "dst": destination,
        },
        sync_endpoints={
            "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
            "ep-dst": SyncEndpoint(
                slug="ep-dst",
                volume="dst",
                snapshots=SnapshotsConfig(
                    engine=engine,
                    retention_rules=RetentionConfig(last=3),
                ),
            ),
        },
        syncs={"s": RsyncSyncConfig(slug="s", source="ep-src", destination="ep-dst")},
    )
    create_seed_sentinels(
        config,
        remote_exec=lambda _vol, command: ssh_run(storage_endpoint, command) and None,
    )
    resolved = resolve_all_endpoints(config)

    def backup(day: int) -> str | None:
        return run(config, resolved, tmp_path, _T0 + timedelta(days=day))

    def on_destination(script: str) -> str:
        return ssh_exec(
            storage_endpoint,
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
    # What the failed backup wrote of the big file: the next one replaces it, except on
    # ZFS, where rsync deleted it.
    if engine == "zfs":
        on_destination(_WAIT_FOR_ROOM)

    assert backup(day=2) is None
    assert on_destination("cat snapshots/*/small; stat -c %s latest/big") == (
        f"onethree{40 * _MIB}\n"
    )
