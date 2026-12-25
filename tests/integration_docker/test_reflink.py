"""Integration tests: reflink snapshots on remote XFS and btrfs filesystems."""

import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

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
    resolve_endpoint_path,
)
from nbkp.policy import Strictness
from nbkp.preflight import DestinationEndpointErrorKind
from nbkp.preflight.testkit import check_sync
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sh import ScriptOptions, generate_script
from nbkp.sync import RunOptions, SyncOutcome
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests._docker_fixtures import ssh_exec, ssh_run

_T0 = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)
_MIB = 1024 * 1024
_FILE_SIZE = 20 * _MIB


def _config(
    tmp_path: Path,
    volume: RemoteVolume,
    endpoint: SshEndpoint,
) -> tuple[Config, ResolvedEndpoints]:
    config = Config(
        ssh_endpoints={"test-server": endpoint},
        volumes={
            "src": LocalVolume(slug="src", path=str(tmp_path / "src")),
            "dst": volume,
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
    create_seed_sentinels(
        config,
        remote_exec=lambda _vol, command: ssh_run(endpoint, command) and None,
    )
    return config, resolve_all_endpoints(config)


def _run_nbkp(
    config: Config,
    resolved: ResolvedEndpoints,
    tmp_path: Path,
    now: datetime,
) -> None:
    outcome = run_backup(
        config,
        RunOptions(
            clock=lambda: now,
            platform=sys.platform,
            resolved_endpoints=resolved,
            strictness=Strictness.IGNORE_NONE,
        ),
        Runtime(environ={"XDG_STATE_HOME": str(tmp_path / "state")}),
    )
    assert not outcome.pipeline.has_preflight_errors, outcome.pipeline.preflight
    [result] = outcome.pipeline.results
    assert (result.outcome, result.warnings) == (SyncOutcome.SUCCESS, ())


def _run_script(
    config: Config,
    resolved: ResolvedEndpoints,
    tmp_path: Path,
    now: datetime,
) -> None:
    script = tmp_path / "backup.sh"
    script.write_text(
        generate_script(
            config,
            ScriptOptions(platform=sys.platform, config_path="test.yaml"),
            now=now,
            resolved_endpoints=resolved,
        ),
    )
    result = subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "XDG_STATE_HOME": str(tmp_path / "state")},
    )
    assert result.returncode == 0, result.stderr
    # The script names snapshots by the second: the next run must not take this one's.
    time.sleep(1)


@pytest.mark.slow
@pytest.mark.parametrize("run", [_run_nbkp, _run_script])
@pytest.mark.parametrize("volume", ["remote_xfs_volume", "remote_btrfs_volume"])
def test_unchanged_files_take_no_more_space(
    run: Callable[[Config, ResolvedEndpoints, Path, datetime], None],
    volume: str,
    request: pytest.FixtureRequest,
    tmp_path: Path,
    docker_ssh_endpoint: SshEndpoint,
) -> None:
    destination = cast("RemoteVolume", request.getfixturevalue(volume))
    path = resolve_endpoint_path(destination, None)
    config, resolved = _config(tmp_path, destination, docker_ssh_endpoint)
    src = tmp_path / "src"
    (src / "big").write_bytes(os.urandom(_FILE_SIZE))
    used_before = _used(docker_ssh_endpoint, path)

    # One more run than max-snapshots keeps, so that the last one prunes. rsync
    # skips a file of the same size and time, hence the different sizes.
    for day, content in enumerate(["one", "three", "fifteen"]):
        (src / "small").write_text(content)
        run(config, resolved, tmp_path, _T0 + timedelta(days=day))

    listing = ssh_exec(
        docker_ssh_endpoint,
        f"cd {path} && cat snapshots/*/small && cat latest/small"
        " && cmp staging/big latest/big",
    )
    assert listing.stdout == "threefifteenfifteen"
    # staging/ and two snapshots hold the file, which takes its space once.
    used = _used(docker_ssh_endpoint, path) - used_before
    assert used < 1.5 * _FILE_SIZE


def _used(endpoint: SshEndpoint, path: str) -> int:
    ssh_exec(endpoint, f"sync -f {path}")
    result = ssh_exec(endpoint, f"df -B1 --output=used {path}")
    return int(result.stdout.splitlines()[1])


def test_an_xfs_formatted_without_reflinks_is_refused(
    tmp_path: Path,
    docker_ssh_endpoint: SshEndpoint,
    remote_xfs_no_reflink_volume: RemoteVolume,
) -> None:
    config, resolved = _config(
        tmp_path,
        remote_xfs_no_reflink_volume,
        docker_ssh_endpoint,
    )

    status = check_sync(
        config.syncs["s"],
        config,
        resolved_endpoints=resolved,
        platform=sys.platform,
    )

    destination = status.destination_endpoint_status
    assert destination is not None
    assert destination.errors == [DestinationEndpointErrorKind.VOL_NO_REFLINK_SUPPORT]
