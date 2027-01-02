"""
Integration tests: Borg syncs, and a remote host.

The host holds the source, and Borg runs there, or it holds the repository of a sync
that runs here.

Most are left to the weekly run, as the local tests cover the same with a repository on
disk, and the end-to-end test backs up with Borg on the storage host.
"""

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import (
    BorgRetentionConfig,
    BorgService,
    BorgSyncConfig,
    Config,
    LocalVolume,
    RemoteVolume,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.demo.graph import S3_BUCKET, S3_PORT
from nbkp.demo.hosts import start_s3_server
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import REMOTE_BACKUP_PATH, S3_SECRET_KEY
from nbkp.syncengine.borg.engine import MINIMUM_VERSION, back_up, check_service
from nbkp.syncengine.engines import version_command
from nbkp.syncengine.process import (
    NO_FILES,
    NO_SECRETS,
    Secrets,
    SentFiles,
    StopMethod,
    run_local_process,
)
from nbkp.syncengine.service import RefusalKind
from nbkp.syncengine.versions import parse_version
from tests._runtime import Capability
from tests._storage_fixtures import ssh_run

_PASSWORD = "correct horse"
_S3_KEY_ID = "demo"
"""That of ``nbkp/demo/services/s3.sh``."""
_SYNC = BorgSyncConfig(
    slug="s",
    destination="r",
    source="data",
    allow_remote=True,
    retention_rules=BorgRetentionConfig(last=1),
)


@pytest.fixture
def remote_base(tmp_path: Path, storage_endpoint: SshEndpoint) -> str:
    """Create a repository and an empty source on the host, and return their folder."""
    base = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}"
    init = (
        'mkdir -p "$1/data" "$1/drive";'
        ' BORG_PASSPHRASE=$2 borg -r "$1/drive/repository" repo-create -e aes256-ocb'
    )
    ssh_run(storage_endpoint, ["sh", "-c", init, "sh", base, _PASSWORD])
    return base


def _config(server: SshEndpoint, volume: RemoteVolume, base: str) -> Config:
    below = base.removeprefix(f"{REMOTE_BACKUP_PATH}/")
    return Config(
        ssh_endpoints={server.slug: server},
        volumes={volume.slug: volume},
        services={
            "r": BorgService(
                slug="r",
                type="borg",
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
        syncs={"s": _SYNC},
    )


@pytest.mark.weekly
def test_its_version_is_found(storage_endpoint: SshEndpoint) -> None:
    result = ssh_run(storage_endpoint, version_command("borg"))
    version = parse_version(result.stdout)
    assert version is not None
    assert version >= MINIMUM_VERSION


@pytest.mark.weekly
def test_it_backs_up_there_and_prunes(
    remote_base: str,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    config = _config(storage_endpoint, remote_backup_volume, remote_base)
    for name in ("a", "b"):
        ssh_run(storage_endpoint, ["touch", f"{remote_base}/data/{name}"])
        result = back_up(
            _SYNC,
            config,
            resolved_endpoints=resolve_all_endpoints(config),
            credential_fn=lambda _: SecretStr(_PASSWORD),
        )
        assert result.returncode == 0, result.stdout
        assert _PASSWORD not in result.stdout

    assert len(_archives(storage_endpoint, remote_base)) == 1


def _archives(server: SshEndpoint, base: str) -> list[str]:
    listing = 'BORG_PASSPHRASE=$2 borg -r "$1/drive/repository" repo-list'
    listed = ssh_run(server, ["sh", "-c", listing, "sh", base, _PASSWORD])
    return listed.stdout.splitlines()


@pytest.mark.weekly
@pytest.mark.needs(Capability.REMOTE_S3)
def test_a_backup_to_a_bucket_can_be_restored(
    remote_base: str,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    """As to Backblaze B2, and any other storage with the API of S3."""
    start_s3_server(storage_endpoint)
    folder = remote_base.rpartition("/")[2]
    address = f"s3:http://127.0.0.1:{S3_PORT}/{S3_BUCKET}/{folder}"
    by_hand = [
        *("env", f"BORG_PASSPHRASE={_PASSWORD}"),
        *(f"AWS_ACCESS_KEY_ID={_S3_KEY_ID}", f"AWS_SECRET_ACCESS_KEY={S3_SECRET_KEY}"),
        *("borg", "--repo", address),
    ]
    ssh_run(storage_endpoint, [*by_hand, "repo-create", "-e", "aes256-ocb"])
    letter = 'echo dear >"$1/data/letter"'
    ssh_run(storage_endpoint, ["sh", "-c", letter, "sh", remote_base])
    secrets = {"p": _PASSWORD, "key-id": _S3_KEY_ID, "key": S3_SECRET_KEY}
    on_host = _config(storage_endpoint, remote_backup_volume, remote_base)
    bucket = BorgService(
        slug="r",
        type="borg",
        repository=address,
        credential_id="p",
        credentials={"AWS_ACCESS_KEY_ID": "key-id", "AWS_SECRET_ACCESS_KEY": "key"},
    )
    config = on_host.model_copy(update={"services": {"r": bucket}})
    resolved = resolve_all_endpoints(config)

    def credential_fn(credential_id: str) -> SecretStr:
        return SecretStr(secrets[credential_id])

    answer = check_service(_SYNC, config, resolved, credential_fn=credential_fn)
    assert answer.repository_id is not None, answer.detail
    result = back_up(
        _SYNC,
        config,
        resolved_endpoints=resolved,
        credential_fn=credential_fn,
    )

    assert result.returncode == 0, result.stdout
    assert S3_SECRET_KEY not in result.stdout
    restored = ssh_run(
        storage_endpoint,
        [*by_hand, "extract", "--stdout", _SYNC.slug, "letter"],
    )
    assert restored.stdout == "dear\n"


def _config_from_here(server: SshEndpoint, base: str, source: Path) -> Config:
    """Return a config that backs up *source*, here, to the repository on *server*."""
    return Config(
        volumes={"here": LocalVolume(slug="here", path=str(source))},
        services={
            "r": BorgService(
                slug="r",
                type="borg",
                repository=(
                    f"ssh://{server.user}@{server.host}:{server.port}"
                    f"/{base}/drive/repository"
                ),
                credential_id="p",
            ),
        },
        sync_endpoints={"data": SyncEndpoint(slug="data", volume="here")},
        syncs={"s": _SYNC},
    )


def test_a_server_can_refuse_to_delete(
    remote_base: str,
    storage_endpoint: SshEndpoint,
    tmp_path: Path,
) -> None:
    """Whoever has the key of the client can then add archives, and lose none."""
    (source := tmp_path / "source").mkdir()
    (source / "a").touch()
    key = tmp_path / "key"
    subprocess.run(["ssh-keygen", "-qt", "ed25519", "-N", "", "-f", key], check=True)
    allowed = (
        'command="borg serve --rest --permissions=no-delete",restrict'
        f" {(tmp_path / 'key.pub').read_text().strip()}"
    )
    add = 'echo "$1" >>~/.ssh/authorized_keys'
    ssh_run(storage_endpoint, ["sh", "-c", add, "sh", allowed])
    # As in the user's own configuration of ssh. In BORG_RSH, Borg ignores the port.
    (programs := tmp_path / "bin").mkdir()
    (programs / "ssh").write_text(
        f"""#!/bin/sh
exec {shutil.which("ssh")} -i {key} -oIdentitiesOnly=yes -oIdentityAgent=none \\
  -oStrictHostKeyChecking=no -oUserKnownHostsFile=/dev/null "$@"
""",
    )
    (programs / "ssh").chmod(0o755)
    environment = [
        "env",
        f"BORG_BASE_DIR={tmp_path}/state",
        # Backups run in their source, where a shim of mise finds no version of Borg.
        f"MISE_GLOBAL_CONFIG_FILE={Path(__file__).parents[2] / 'mise.toml'}",
        f"PATH={programs}:{os.environ['PATH']}",
    ]
    config = _config_from_here(storage_endpoint, remote_base, source)
    keep_all = _SYNC.model_copy(update={"retention_rules": None})

    def run_process(
        cmd: list[str],
        on_output: Callable[[str], None] | None,
        *,
        stop: StopMethod,
        secrets: Secrets = NO_SECRETS,
        files: SentFiles = NO_FILES,
    ) -> subprocess.CompletedProcess[str]:
        return run_local_process(
            [*environment, *cmd],
            on_output,
            stop=stop,
            secrets=secrets,
            files=files,
        )

    def run(sync: BorgSyncConfig) -> subprocess.CompletedProcess[str]:
        return back_up(
            sync,
            config,
            resolved_endpoints={},
            credential_fn=lambda _: SecretStr(_PASSWORD),
            run_process=run_process,
        )

    first = run(keep_all)
    assert first.returncode == 0, first.stdout
    assert run(_SYNC).returncode != 0
    assert len(_archives(storage_endpoint, remote_base)) == 2


@pytest.mark.weekly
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
    # No test knows the id beforehand.
    assert (answer.repository_id is not None) is (password == _PASSWORD)
