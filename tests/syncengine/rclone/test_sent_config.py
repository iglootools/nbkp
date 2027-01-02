"""Tests for what nbkp refuses to send of rclone's configuration, and where it does."""

from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    SshEndpoint,
    SyncEndpoint,
)
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.syncengine.configfile import ConfigFileError
from nbkp.syncengine.rclone.check import check_service
from nbkp.syncengine.rclone.engine import describe_transfer, transfer
from nbkp.syncengine.service import RefusalKind, ServiceAnswer, ServiceState
from tests.fakes import FakeCommandRunner, completed
from tests.rclone_config import sentinel_of

_READY = completed(stdout=sentinel_of())

_SYNC = RcloneSyncConfig(
    slug="s",
    destination="cloud",
    source="data",
    path="bucket",
    allow_remote=True,
)


def _config(path: Path, *, remote: bool = True) -> Config:
    return Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.local")},
        volumes={
            "v": RemoteVolume(slug="v", ssh_endpoint="nas", path="/v")
            if remote
            else LocalVolume(slug="v", path="/v"),
        },
        services={
            "cloud": RcloneService(
                slug="cloud",
                type="rclone",
                remote="cloud",
                credential_id="p",
                config_file=str(path),
                send_config_file=True,
            ),
        },
        sync_endpoints={"data": SyncEndpoint(slug="data", volume="v")},
        syncs={"s": _SYNC},
    )


_CLEAR = "# a comment\n[cloud]\ntype = b2\nkey = s3cret\n"


@pytest.fixture(params=[_CLEAR, f"{_CLEAR}RCLONE_ENCRYPT_V0:\n", ""])
def clear(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    path = tmp_path / "rclone.conf"
    path.write_text(request.param)
    return path


def test_what_rclone_encrypted_is_sent(tmp_path: Path) -> None:
    content = (
        "# Encrypted rclone configuration File\n"
        + "\n" * 50
        + "RCLONE_ENCRYPT_V0:\nabc\n"
    )
    (tmp_path / "rclone.conf").write_text(content)
    config = _config(tmp_path / "rclone.conf")
    run = FakeCommandRunner().on("sh", returns=_READY)

    answer = check_service(
        _SYNC,
        config,
        resolve_all_endpoints(config),
        credential_fn=lambda _: SecretStr("pass word"),
        run=run,
    )

    assert answer == ServiceAnswer(sentinel=sentinel_of())
    [call] = run.calls
    assert call.stdin is not None
    assert "+RCLONE_ENCRYPT_V0:\n+abc\n" in call.stdin
    assert not any("pass word" in arg or "abc" in arg for arg in call.cmd)


def test_secrets_in_clear_never_leave(clear: Path) -> None:
    """Whether or not the password could be asked for."""
    config = _config(clear)
    run = FakeCommandRunner()

    answer = check_service(
        _SYNC,
        config,
        resolve_all_endpoints(config),
        credential_fn=None,
        run=run,
    )

    assert answer == ServiceAnswer(
        ServiceState.FILE_REFUSED,
        str(clear),
        RefusalKind.FILE_NOT_ENCRYPTED,
    )
    assert run.calls == []
    with pytest.raises(ConfigFileError):
        transfer(
            _SYNC,
            config,
            resolved_endpoints=resolve_all_endpoints(config),
            credential_fn=lambda _: SecretStr("p"),
        )


def test_a_sync_of_this_machine_uses_the_file_where_it_is(clear: Path) -> None:
    config = _config(clear, remote=False)
    run = FakeCommandRunner().on("sh", returns=_READY)

    check_service(_SYNC, config, {}, credential_fn=lambda _: SecretStr("p"), run=run)

    [call] = run.calls
    assert str(clear) in call.cmd
    assert "s3cret" not in (call.stdin or "")


@pytest.mark.parametrize("remote", [True, False])
def test_a_preview_says_that_a_copy_is_sent(clear: Path, *, remote: bool) -> None:
    config = _config(clear, remote=remote)
    lines = describe_transfer(
        _SYNC,
        config,
        resolved_endpoints=resolve_all_endpoints(config),
    )
    assert any("a copy of" in line for line in lines) is remote
