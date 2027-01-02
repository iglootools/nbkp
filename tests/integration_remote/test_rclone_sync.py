"""
Integration tests: an rclone sync runs on the remote host that holds its volume.

That host has the rclone of its distribution, which is much older than the one the
other tests use.
"""

import secrets
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    ServiceSlug,
    SshEndpoint,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import REMOTE_BACKUP_PATH
from nbkp.syncengine.rclone.check import check_service, mark_folder
from nbkp.syncengine.rclone.engine import transfer
from nbkp.syncengine.service import RefusalKind, ServiceAnswer, ServiceState
from tests._storage_fixtures import ssh_run
from tests.rclone_config import (
    FOLDER_ID,
    PASSWORD,
    Storage,
    encrypt,
    sentinel_of,
    write_config,
)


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


# Prints its process id and port, once it listens.
_SERVE = """
mkdir -p "$1" && cd "$1" || exit 1
rclone serve sftp "$1" --addr 127.0.0.1:0 --user me --pass "$2" --config /dev/null \\
  --cache-dir "$1/cache" --dir-cache-time 1ms </dev/null >server.log 2>&1 &
for _ in $(seq 100); do
  port=$(sed -n 's/.*listening on 127.0.0.1:\\([0-9]*\\).*/\\1/p' server.log)
  [ -z "$port" ] || { echo "$! $port"; exit; }
  sleep 0.1
done
cat server.log >&2
exit 1
"""


@pytest.fixture
def storage(tmp_path: Path, storage_endpoint: SshEndpoint) -> Iterator[Storage]:
    """Serve a directory of the host to itself, for its rclone to reach."""
    base, password = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}", secrets.token_hex(16)
    started = ssh_run(storage_endpoint, ["sh", "-c", _SERVE, "sh", base, password])
    pid, port = started.stdout.split()
    yield Storage(base, int(port), password)
    ssh_run(storage_endpoint, ["kill", pid])


@pytest.fixture
def remote_base(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    storage: Storage,
) -> str:
    """Set up rclone's own configuration on the host, and return a directory there."""
    base = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}"
    write_config(tmp_path / "rclone.conf", f"{base}/cloud", storage)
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
            path="bucket",
            allow_remote=True,
            source="data" if exports else "cloud",
            destination="cloud" if exports else "data",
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
        destination="cloud",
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


@pytest.fixture
def sent_config(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
    storage: Storage,
) -> Config:
    """Return a config whose rclone configuration is here, and nowhere on the host."""
    base = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}"
    write_config(tmp_path / "rclone.conf", f"{base}/cloud", storage)
    ssh_run(storage_endpoint, ["mkdir", "-p", f"{base}/data", f"{base}/cloud"])
    ssh_run(storage_endpoint, ["touch", f"{base}/data/a"])
    sync = RcloneSyncConfig(
        slug="s",
        destination="cloud",
        path="bucket",
        source="data",
        allow_remote=True,
    )
    config = _config(
        storage_endpoint,
        remote_backup_volume,
        f"{tmp_path.name}/data",
        sync,
    )
    service = config.services[ServiceSlug("cloud")].model_copy(
        update={
            "config_file": str(tmp_path / "rclone.conf"),
            "send_config_file": True,
        },
    )
    return config.model_copy(update={"services": {"cloud": service}})


def _copies(server: SshEndpoint) -> str:
    """Return the temporary directories that hold an rclone configuration."""
    find = 'find "${TMPDIR:-/tmp}" -name RCLONE_CONFIG 2>/dev/null; true'
    return ssh_run(server, ["sh", "-c", find]).stdout


def test_a_configuration_is_sent_and_leaves_nothing_behind(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    sent_config: Config,
) -> None:
    sync = sent_config.syncs[SyncSlug("s")]
    assert isinstance(sync, RcloneSyncConfig)
    endpoints = resolve_all_endpoints(sent_config)

    def credential_fn(_: str) -> SecretStr:
        return SecretStr(PASSWORD)

    answer = mark_folder(
        sync,
        sent_config,
        endpoints,
        folder_id=FOLDER_ID,
        credential_fn=credential_fn,
    )
    assert answer == ServiceAnswer(sentinel=sentinel_of()), answer.detail
    result = transfer(
        sync,
        sent_config,
        resolved_endpoints=endpoints,
        credential_fn=credential_fn,
    )

    assert result.returncode == 0, result.stdout
    cloud = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}/cloud/bucket"
    assert ssh_run(storage_endpoint, ["ls", "-A", cloud]).stdout.split() == [
        ".nbkp-dst",
        "a",
    ]
    assert _copies(storage_endpoint) == ""


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (
            '[my drive]\ntype = drive\ntoken = {"access_token":"a"}\n',
            ServiceAnswer(
                ServiceState.FILE_REFUSED,
                "my drive",
                RefusalKind.FILE_RENEWS_SIGN_IN,
            ),
        ),
        (
            '[cloud]\ntype = union\nupstreams = s3:a "/mnt/my usb"\n',
            ServiceAnswer(ServiceState.LOCAL_FOLDER, "/mnt/my usb"),
        ),
    ],
)
def test_an_old_rclone_tells_what_a_configuration_has(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    sent_config: Config,
    content: str,
    expected: ServiceAnswer,
) -> None:
    path = tmp_path / "rclone.conf"
    path.write_text(content)
    encrypt(path)
    sync = sent_config.syncs[SyncSlug("s")]
    assert isinstance(sync, RcloneSyncConfig)

    answer = check_service(
        sync,
        sent_config,
        resolve_all_endpoints(sent_config),
        credential_fn=lambda _: SecretStr(PASSWORD),
    )

    assert answer == expected
    assert _copies(storage_endpoint) == ""
