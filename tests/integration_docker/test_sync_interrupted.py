"""
Integration tests: interrupting a sync stops rsync everywhere it runs.

An rsync left running would go on writing into a snapshot the run removes, and keep
the drive busy when the run unmounts it.
"""

import time
from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncOptions,
    RsyncSyncConfig,
    SshEndpoint,
    SyncConfig,
    SyncEndpoint,
    Volume,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.docker import REMOTE_BACKUP_PATH
from nbkp.syncengine.rsync.command import ProgressMode, run_rsync
from tests._docker_fixtures import ssh_run


def _slow_config(
    server: SshEndpoint,
    src: Volume,
    dst: Volume,
    name: str,
) -> tuple[SyncConfig, Config]:
    """Return a sync of ``<name>-src`` that would take about a minute."""
    sync = RsyncSyncConfig(
        slug="slow",
        source="src",
        destination="dst",
        rsync_options=RsyncOptions(extra_options=["--bwlimit=500"]),
    )
    config = Config(
        ssh_endpoints={server.slug: server},
        volumes={"src": src, "dst": dst},
        sync_endpoints={
            "src": SyncEndpoint(slug="src", volume="src", subdir=f"{name}-src"),
            "dst": SyncEndpoint(slug="dst", volume="dst", subdir=f"{name}-dst"),
        },
        syncs={"slow": sync},
    )
    return sync, config


def _seed_source(server: SshEndpoint, name: str) -> None:
    source = f"{REMOTE_BACKUP_PATH}/{name}-src"
    ssh_run(server, ["mkdir", source])
    ssh_run(server, ["truncate", "-s", "30M", f"{source}/file"])


def _run_and_interrupt(sync: SyncConfig, config: Config) -> None:
    def interrupt(_chunk: str) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_rsync(
            sync,
            config,
            progress=ProgressMode.OVERALL,
            on_output=interrupt,
            resolved_endpoints=resolve_all_endpoints(config),
        )


def test_no_rsync_is_left_on_the_host(
    tmp_path: Path,
    docker_ssh_endpoint: SshEndpoint,
    docker_remote_volume: RemoteVolume,
) -> None:
    """Regression: killing ssh left the rsync it had started on the host running."""
    _seed_source(docker_ssh_endpoint, tmp_path.name)
    sync, config = _slow_config(
        docker_ssh_endpoint,
        docker_remote_volume.model_copy(update={"slug": "src"}),
        docker_remote_volume.model_copy(update={"slug": "dst"}),
        tmp_path.name,
    )

    _run_and_interrupt(sync, config)

    # Matched on the test's own path: other tests share the container.
    left = ssh_run(
        docker_ssh_endpoint,
        ["pgrep", "-af", f"^rsync.*{tmp_path.name}-src"],
        check=False,
    )
    assert left.stdout == ""


def test_nothing_is_written_here_after_the_interruption(
    tmp_path: Path,
    docker_ssh_endpoint: SshEndpoint,
    docker_remote_volume: RemoteVolume,
) -> None:
    """Regression: rsync was killed, and its receiving process went on writing."""
    _seed_source(docker_ssh_endpoint, tmp_path.name)
    sync, config = _slow_config(
        docker_ssh_endpoint,
        docker_remote_volume.model_copy(update={"slug": "src"}),
        LocalVolume(slug="dst", path=str(tmp_path)),
        tmp_path.name,
    )

    _run_and_interrupt(sync, config)

    before = _bytes_under(tmp_path)
    time.sleep(1.5)
    assert _bytes_under(tmp_path) == before


def _bytes_under(directory: Path) -> int:
    return sum(p.stat().st_size for p in directory.rglob("*") if p.is_file())
