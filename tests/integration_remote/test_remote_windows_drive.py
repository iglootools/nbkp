"""Integration test: a backup over SSH to a WSL2 host, on a drive of its Windows."""

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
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
)
from nbkp.remote.resolution import resolve_all_endpoints
from tests._runtimes import Capability
from tests._runtimes.wsl2 import WITHOUT_PERMISSIONS
from tests._storage_fixtures import ssh_exec, ssh_run
from tests._whole_runs import WholeRun, run_nbkp, run_script

pytestmark = pytest.mark.needs(Capability.WINDOWS_DISK)

_T0 = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)


@pytest.fixture
def destination(storage_endpoint: SshEndpoint) -> Generator[str]:
    """Create a destination on the drive, mounted as WSL does by default."""
    parent = WITHOUT_PERMISSIONS / "Users/Public"
    path = ssh_run(storage_endpoint, ["mktemp", "-d", "-p", str(parent)]).stdout.strip()
    ssh_exec(
        storage_endpoint,
        f"cd {path} && mkdir snapshots && ln -s /dev/null latest"
        " && touch .nbkp-vol .nbkp-dst",
    )
    yield path
    ssh_run(storage_endpoint, ["rm", "-rf", path])


@pytest.mark.parametrize("run", [run_nbkp, run_script])
def test_snapshots_share_unchanged_files(
    run: WholeRun,
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    destination: str,
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    for name in (".nbkp-vol", ".nbkp-src"):
        (src / name).touch()
    (src / "data").write_text("same")
    config = Config(
        ssh_endpoints={storage_endpoint.slug: storage_endpoint},
        volumes={
            "src": LocalVolume(slug="src", path=str(src)),
            "dst": RemoteVolume(
                slug="dst",
                ssh_endpoint=storage_endpoint.slug,
                path=destination,
            ),
        },
        sync_endpoints={
            "src": SyncEndpoint(slug="src", volume="src"),
            "dst": SyncEndpoint(
                slug="dst",
                volume="dst",
                snapshots=SnapshotsConfig(engine="hard-link"),
            ),
        },
        syncs={"s": RsyncSyncConfig(slug="s", source="src", destination="dst")},
    )
    resolved = resolve_all_endpoints(config)

    for day in range(2):
        assert run(config, resolved, tmp_path, _T0 + timedelta(days=day)) is None

    links = ssh_exec(storage_endpoint, f"stat -c %h {destination}/snapshots/*/data")
    assert links.stdout.split() == ["2", "2"]
