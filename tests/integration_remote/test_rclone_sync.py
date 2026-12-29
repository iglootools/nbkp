"""
Integration tests: an rclone sync runs on the remote host that holds its volume.

That host has the rclone of its distribution, which is much older than the one the
other tests use.
"""

from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import REMOTE_BACKUP_PATH
from nbkp.syncengine.rclone.engine import check_service, transfer
from nbkp.syncengine.service import ServiceState
from tests._storage_fixtures import ssh_run
from tests.rclone_config import PASSWORD, write_config


def _config(
    server: SshEndpoint,
    volume: RemoteVolume,
    subdir: str,
    sync: RcloneSyncConfig,
) -> Config:
    return Config(
        ssh_endpoints={server.slug: server},
        volumes={volume.slug: volume},
        services={
            "cloud": RcloneService(
                slug="cloud",
                type="rclone",
                remote="cloud",
                credential_id="p",
            ),
        },
        sync_endpoints={
            "data": SyncEndpoint(slug="data", volume=volume.slug, subdir=subdir),
        },
        syncs={sync.slug: sync},
    )


@pytest.fixture
def remote_base(tmp_path: Path, storage_endpoint: SshEndpoint) -> str:
    """Set up rclone's own configuration on the host, and return a directory there."""
    base = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}"
    write_config(tmp_path / "rclone.conf", f"{base}/cloud")
    install = (
        'mkdir -p "$2/data" "$2/cloud" "$HOME/.config/rclone";'
        ' printf %s "$1" >"$HOME/.config/rclone/rclone.conf"'
    )
    text = (tmp_path / "rclone.conf").read_text()
    ssh_run(storage_endpoint, ["sh", "-c", install, "sh", text, base])
    return base


def test_it_exports_then_imports_there(
    remote_base: str,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    subdir = f"{remote_base.removeprefix(f'{REMOTE_BACKUP_PATH}/')}/data"
    data = f"{remote_base}/data"
    ssh_run(storage_endpoint, ["touch", f"{data}/a", f"{data}/.nbkp-src"])
    export, import_ = (
        RcloneSyncConfig(
            slug="s",
            service="cloud",
            path="bucket",
            allow_remote=True,
            source="data" if exports else None,
            destination=None if exports else "data",
        )
        for exports in (True, False)
    )

    def run(sync: RcloneSyncConfig) -> None:
        config = _config(storage_endpoint, remote_backup_volume, subdir, sync)
        result = transfer(
            sync,
            config,
            resolved_endpoints=resolve_all_endpoints(config),
            credential_fn=lambda _: SecretStr(PASSWORD),
        )
        assert result.returncode == 0, result.stdout

    run(export)
    ssh_run(storage_endpoint, ["touch", f"{data}/old"])
    run(import_)

    listing = ssh_run(storage_endpoint, ["ls", "-A", f"{remote_base}/cloud/bucket"])
    assert listing.stdout.split() == ["a"]
    listing = ssh_run(storage_endpoint, ["ls", "-A", data])
    assert listing.stdout.split() == [".nbkp-src", "a"]


@pytest.mark.parametrize(
    ("password", "state"),
    [(PASSWORD, ServiceState.READY), ("wrong", ServiceState.REFUSED)],
)
def test_the_hosts_own_configuration_is_checked(
    remote_base: str,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
    password: str,
    state: ServiceState,
) -> None:
    sync = RcloneSyncConfig(
        slug="s",
        service="cloud",
        path="bucket",
        source="data",
        allow_remote=True,
    )
    subdir = f"{remote_base.removeprefix(f'{REMOTE_BACKUP_PATH}/')}/data"
    config = _config(storage_endpoint, remote_backup_volume, subdir, sync)
    answer = check_service(
        sync,
        config,
        resolve_all_endpoints(config),
        credential_fn=lambda _: SecretStr(password),
    )
    assert answer.state is state, answer.detail
