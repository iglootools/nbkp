"""Integration tests: a command sync runs on the remote host that holds its data."""

import time
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import (
    CommandSyncConfig,
    Config,
    RemoteVolume,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import REMOTE_BACKUP_PATH
from nbkp.syncengine.command.availability import is_available
from nbkp.syncengine.command.command import run_command
from tests._storage_fixtures import ssh_run


def _config(
    server: SshEndpoint,
    volume: RemoteVolume,
    name: str,
    *command: str,
) -> tuple[CommandSyncConfig, Config]:
    """Return a sync that runs *command* over ``<name>/in dir`` and ``<name>/out``."""
    sync = CommandSyncConfig(
        slug="s",
        source="in",
        destination="out",
        command=list(command),
    )
    base = f"{REMOTE_BACKUP_PATH}/{name}"
    ssh_run(server, ["mkdir", "-p", f"{base}/in dir", f"{base}/out"])
    ssh_run(server, ["touch", f"{base}/in dir/a file"])
    config = Config(
        ssh_endpoints={server.slug: server},
        volumes={volume.slug: volume},
        sync_endpoints={
            "in": SyncEndpoint(slug="in", volume=volume.slug, subdir=f"{name}/in dir"),
            "out": SyncEndpoint(slug="out", volume=volume.slug, subdir=f"{name}/out"),
        },
        syncs={"s": sync},
    )
    return sync, config


def test_it_runs_on_the_host_with_its_arguments_intact(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    sync, config = _config(
        storage_endpoint,
        remote_backup_volume,
        tmp_path.name,
        "cp",
        "{source}/a file",
        "{destination}/$HOME;copy",
    )

    result = run_command(sync, config, resolved_endpoints=resolve_all_endpoints(config))

    assert result.returncode == 0, result.stdout
    listed = ssh_run(
        storage_endpoint,
        ["ls", f"{REMOTE_BACKUP_PATH}/{tmp_path.name}/out"],
    )
    assert listed.stdout.splitlines() == ["$HOME;copy"]


def test_its_exit_code_is_the_commands(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    sync, config = _config(
        storage_endpoint,
        remote_backup_volume,
        tmp_path.name,
        *("sh", "-c", "echo broken >&2; exit 7"),
    )

    result = run_command(sync, config, resolved_endpoints=resolve_all_endpoints(config))

    assert result.returncode == 7
    assert "broken" in result.stdout


def test_an_interruption_stops_it_on_the_host(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    marker = f"{tmp_path.name}-interrupted"
    sync, config = _config(
        storage_endpoint,
        remote_backup_volume,
        tmp_path.name,
        *("sh", "-c", "echo started; exec tail -f /dev/null", marker),
    )

    def interrupt(_chunk: str) -> None:
        raise KeyboardInterrupt

    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        run_command(
            sync,
            config,
            on_output=interrupt,
            resolved_endpoints=resolve_all_endpoints(config),
        )

    # Stopped by its input ending, not killed here once the grace period was over.
    assert time.monotonic() - started < 8
    left = ssh_run(storage_endpoint, ["pgrep", "-af", marker], check=False)
    assert left.stdout == ""


def test_its_availability_is_checked_on_the_host(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    sync, config = _config(
        storage_endpoint,
        remote_backup_volume,
        tmp_path.name,
        "true",
    )

    def available(*check: str) -> bool:
        return is_available(
            sync.model_copy(update={"available_when": list(check)}),
            config,
            resolve_all_endpoints(config),
        )

    assert available("test", "-f", "{source}/a file")
    assert not available("test", "-f", "{source}/other")


def test_its_secret_reaches_the_host_without_showing(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    """The output has the host's processes too: the secret would be masked there."""
    script = 'printf %s "$TOKEN" > "$1/token"; ps -ef'
    sync, config = _config(
        storage_endpoint,
        remote_backup_volume,
        tmp_path.name,
        *("sh", "-c", script, "sh", "{destination}"),
    )

    result = run_command(
        sync.model_copy(
            update={"credentials": {"TOKEN": "a-token"}, "allow_remote": True},
        ),
        config,
        resolved_endpoints=resolve_all_endpoints(config),
        credential_fn=lambda _: SecretStr("nbkp's secret\nin two lines"),
    )

    assert result.returncode == 0, result.stdout
    assert "ps -ef" in result.stdout
    assert "***" not in result.stdout
    token = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}/out/token"
    stored = ssh_run(storage_endpoint, ["cat", token]).stdout
    assert stored == "nbkp's secret\nin two lines"


def test_its_file_reaches_the_host_and_is_deleted(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    remote_backup_volume: RemoteVolume,
) -> None:
    (tmp_path / "a.conf").write_text("it's\n\n$HOME\n")
    sync, config = _config(
        storage_endpoint,
        remote_backup_volume,
        tmp_path.name,
        *("sh", "-c", 'cp "$CONF" "$1/got"; echo "$CONF"', "sh", "{destination}"),
    )

    result = run_command(
        sync.model_copy(update={"config_files": {"CONF": str(tmp_path / "a.conf")}}),
        config,
        resolved_endpoints=resolve_all_endpoints(config),
    )

    assert result.returncode == 0, result.stdout
    got = f"{REMOTE_BACKUP_PATH}/{tmp_path.name}/out/got"
    assert ssh_run(storage_endpoint, ["cat", got]).stdout == "it's\n\n$HOME\n"
    copy = result.stdout.strip()
    assert ssh_run(storage_endpoint, ["ls", copy], check=False).returncode != 0
