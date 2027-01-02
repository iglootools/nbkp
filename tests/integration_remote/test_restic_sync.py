"""
Integration tests: a restic sync runs on the remote host that holds its source.

That host has the restic of its distribution, which is older than the one the other
tests use.
"""

from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    RemoteVolume,
    ResticRetentionConfig,
    ResticService,
    ResticSyncConfig,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import REMOTE_BACKUP_PATH
from nbkp.syncengine.engines import version_command
from nbkp.syncengine.restic.engine import MINIMUM_VERSION, check_service, transfer
from nbkp.syncengine.service import RefusalKind
from nbkp.syncengine.versions import parse_version
from tests._storage_fixtures import ssh_run

_PASSWORD = "correct horse"
_SYNC = ResticSyncConfig(
    slug="s",
    destination="r",
    source="data",
    allow_remote=True,
    retention_rules=ResticRetentionConfig(last=1),
)


@pytest.fixture
def remote_base(tmp_path: Path, storage_endpoint: SshEndpoint) -> str:
    """Create a repository and an empty source on the host, and return their folder."""
    base = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}"
    init = 'mkdir -p "$1/data"; RESTIC_PASSWORD=$2 restic -r "$1/drive/repository" init'
    ssh_run(storage_endpoint, ["sh", "-c", init, "sh", base, _PASSWORD])
    return base


def _config(
    server: SshEndpoint,
    volume: RemoteVolume,
    base: str,
    sync: ResticSyncConfig = _SYNC,
) -> Config:
    below = base.removeprefix(f"{REMOTE_BACKUP_PATH}/")
    return Config(
        ssh_endpoints={server.slug: server},
        volumes={volume.slug: volume},
        services={
            "r": ResticService(
                slug="r",
                type="restic",
                sync_endpoint="drive",
                credential_id="p",
            ),
        },
        sync_endpoints={
            "data": SyncEndpoint(
                slug="data",
                volume=volume.slug,
                subdir=f"{below}/data",
            ),
            "drive": SyncEndpoint(
                slug="drive",
                volume=volume.slug,
                subdir=f"{below}/drive",
            ),
        },
        syncs={sync.slug: sync},
    )


def test_its_version_is_found(storage_endpoint: SshEndpoint) -> None:
    result = ssh_run(storage_endpoint, version_command("restic"))
    version = parse_version(result.stdout)
    assert version is not None
    assert version >= MINIMUM_VERSION


def test_it_backs_up_there_and_forgets(
    remote_base: str,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    config = _config(storage_endpoint, remote_backup_volume, remote_base)
    for name in ("a", "b"):
        ssh_run(storage_endpoint, ["touch", f"{remote_base}/data/{name}"])
        result = transfer(
            _SYNC,
            config,
            resolved_endpoints=resolve_all_endpoints(config),
            credential_fn=lambda _: SecretStr(_PASSWORD),
        )
        assert result.returncode == 0, result.stdout
        assert _PASSWORD not in result.stdout

    snapshots = ssh_run(
        storage_endpoint,
        ["ls", f"{remote_base}/drive/repository/snapshots"],
    )
    assert len(snapshots.stdout.split()) == 1


def test_it_restores_there(
    remote_base: str,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    back = ResticSyncConfig(
        slug="back",
        source="r",
        destination="data",
        snapshots_of="s",
        allow_remote=True,
    )
    data = f"{remote_base}/data"
    ssh_run(storage_endpoint, ["touch", f"{data}/a"])
    for sync in (_SYNC, back):
        config = _config(storage_endpoint, remote_backup_volume, remote_base, sync)
        result = transfer(
            sync,
            config,
            resolved_endpoints=resolve_all_endpoints(config),
            credential_fn=lambda _: SecretStr(_PASSWORD),
        )
        assert result.returncode == 0, result.stdout
        assert _PASSWORD not in result.stdout
        if sync is _SYNC:
            ssh_run(storage_endpoint, ["mv", f"{data}/a", f"{data}/renamed"])

    assert ssh_run(storage_endpoint, ["ls", data]).stdout.split() == ["a"]


@pytest.mark.parametrize(
    ("password", "refusal"),
    [(_PASSWORD, RefusalKind.OTHER), ("wrong", RefusalKind.WRONG_PASSWORD)],
)
def test_the_password_is_tried_there(
    remote_base: str,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
    password: str,
    refusal: RefusalKind,
) -> None:
    config = _config(storage_endpoint, remote_backup_volume, remote_base)
    answer = check_service(
        _SYNC,
        config,
        resolve_all_endpoints(config),
        credential_fn=lambda _: SecretStr(password),
    )
    assert answer.refusal is refusal, answer.detail
    assert (answer.repository_id is not None) is (password == _PASSWORD)
