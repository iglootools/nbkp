"""Tests for what troubleshoot says about the repository of a restic sync."""

from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from nbkp.cliwiring.invocation import Invocation
from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    ResticService,
    ResticSyncConfig,
    SshEndpoint,
    SyncEndpoint,
    UdisksMountConfig,
)
from nbkp.preflight.output import TroubleshootContext
from nbkp.preflight.output.remediation.sync import format_sync_error_fix
from nbkp.preflight.status.sync import SyncErrorKind
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.syncengine.service import RefusalKind

_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_BUCKET = "s3:https://s3.example.com/bucket/docs"
_FOUND_ID = "90af9a3fe7" + "b" * 54


def _fix(
    error: SyncErrorKind,
    refusal: RefusalKind = RefusalKind.OTHER,
    repository: str | None = _BUCKET,
    *,
    remote: bool = False,
    mount: UdisksMountConfig | None = None,
) -> str:
    sync = ResticSyncConfig(
        slug="s",
        destination="r",
        source="data",
        allow_remote=remote,
    )
    config = Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.local")},
        volumes={
            "v": RemoteVolume(slug="v", ssh_endpoint="nas", path="/v")
            if remote
            else LocalVolume(slug="v", path="/v", mount=mount),
        },
        services={
            "r": ResticService(
                slug="r",
                type="restic",
                repository=repository,
                sync_endpoint="drive" if repository is None else None,
                repository_id="5d0c1f7b2e",
                credential_id="password",
                credentials={"AWS_SECRET_ACCESS_KEY": "bucket-key"},
            ),
        },
        sync_endpoints={
            "data": SyncEndpoint(slug="data", volume="v", subdir="data"),
            "drive": SyncEndpoint(slug="drive", volume="v", subdir="drive"),
        },
        syncs={"s": sync},
    )
    console = Console(file=(out := StringIO()), width=400)
    for line in format_sync_error_fix(
        sync,
        error,
        TroubleshootContext(
            config=config,
            resolved_endpoints=resolve_all_endpoints(config),
            invocation=Invocation(config_path=Path("/etc/nbkp")),
        ),
        refusal_kind=refusal,
        service_refusal=_FOUND_ID,
    ):
        console.print(line)
    return out.getvalue()


@pytest.mark.parametrize("remote", [False, True])
def test_a_missing_repository_is_created_from_here(*, remote: bool) -> None:
    """The options of nbkp come before ``--``, as restic would take them for its own."""
    fix = _fix(
        SyncErrorKind.SERVICE_REFUSED,
        RefusalKind.REPOSITORY_MISSING,
        remote=remote,
    )
    assert "nbkp services exec r -c /etc/nbkp -- restic init " in fix
    assert "If there was one, correct the address" in fix


@pytest.mark.parametrize(
    ("repository", "address"),
    [("rclone:drive:docs", "rclone:drive:docs"), (None, "/v/drive/repository")],
)
def test_a_repository_that_only_its_host_knows_is_created_there(
    repository: str | None,
    address: str,
) -> None:
    fix = _fix(
        SyncErrorKind.SERVICE_REFUSED,
        RefusalKind.REPOSITORY_MISSING,
        repository,
        remote=True,
    )
    assert "ssh" in fix
    assert f"restic --repo {address} init" in fix
    assert "services exec" not in fix


def test_a_repository_on_a_drive_is_created_once_it_is_mounted() -> None:
    fix = _fix(
        SyncErrorKind.SERVICE_REFUSED,
        RefusalKind.REPOSITORY_MISSING,
        None,
        mount=UdisksMountConfig(engine="udisks", device_uuid=_UUID),
    )
    init = fix.index("-- restic --repo /v/drive/repository init")
    assert fix.index("nbkp disks mount --volume v") < init


def test_a_repository_on_a_drive_is_looked_at_once_it_is_mounted() -> None:
    fix = _fix(
        SyncErrorKind.SERVICE_REPOSITORY_NOT_CONFIRMED,
        RefusalKind.REPOSITORY_ID_NOT_WRITTEN,
        None,
        mount=UdisksMountConfig(engine="udisks", device_uuid=_UUID),
    )
    look = fix.index("-- restic --repo /v/drive/repository snapshots")
    assert fix.index("nbkp disks mount --volume v") < look


def test_a_repository_on_a_volume_that_stays_is_not_mounted() -> None:
    fix = _fix(SyncErrorKind.SERVICE_REFUSED, RefusalKind.REPOSITORY_MISSING, None)
    assert "-- restic --repo /v/drive/repository init" in fix
    assert "disks mount" not in fix


def test_a_wrong_password_asks_for_that_secret_only() -> None:
    fix = _fix(SyncErrorKind.SERVICE_REFUSED, RefusalKind.WRONG_PASSWORD)
    assert "keyring set nbkp password" in fix
    assert "bucket-key" not in fix


def test_a_refusal_of_the_storage_names_every_secret() -> None:
    fix = _fix(SyncErrorKind.SERVICE_REFUSED)
    assert "-- restic cat config" in fix
    assert "keyring set nbkp bucket-key" in fix


def test_an_absence_can_be_tried_by_hand() -> None:
    assert "-- restic cat config" in _fix(SyncErrorKind.SERVICE_UNAVAILABLE)


@pytest.mark.parametrize(
    ("refusal", "problem"),
    [
        (RefusalKind.REPOSITORY_ID_NOT_WRITTEN, "does not say which repository"),
        (RefusalKind.ANOTHER_REPOSITORY, "is not the repository 5d0c1f7b2e"),
    ],
)
def test_the_line_to_write_comes_after_a_look_at_the_repository(
    refusal: RefusalKind,
    problem: str,
) -> None:
    fix = _fix(SyncErrorKind.SERVICE_REPOSITORY_NOT_CONFIRMED, refusal)
    assert problem in fix
    look = fix.index("-- restic snapshots")
    assert look < fix.index('repository-id: "90af9a3fe7"')


def test_a_remote_that_is_a_local_folder_becomes_a_sync_endpoint() -> None:
    fix = _fix(SyncErrorKind.SERVICE_LOCAL_FOLDER, repository="rclone:drive:docs")
    assert "replace `repository` with `sync-endpoint`" in fix
