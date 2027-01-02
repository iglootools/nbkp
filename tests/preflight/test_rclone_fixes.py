"""Tests for what troubleshoot says about the service of an rclone sync."""

from dataclasses import replace
from io import StringIO

import pytest
from rich.console import Console

from nbkp.cliwiring.invocation import Invocation
from nbkp.config import (
    CloudFolder,
    Config,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    RemoteVolume,
    ServiceSlug,
    SshEndpoint,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.identity.cloud import FolderLook
from nbkp.identity.findings import IdentityFindings
from nbkp.identity.lock_update import LockUpdate
from nbkp.identity.places import FoundPlace, PlaceStatus
from nbkp.lockfile import Lock
from nbkp.preflight.output import TroubleshootContext
from nbkp.preflight.output.remediation.sync import format_sync_error_fix
from nbkp.preflight.status.sync import SyncErrorKind
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.syncengine.rclone.sharing import Sharing, SharingKind
from nbkp.syncengine.service import RefusalKind


def _look(status: PlaceStatus) -> FolderLook:
    return FolderLook(
        SyncSlug("s"),
        CloudFolder(ServiceSlug("cloud"), ""),
        "photos:",
        ".nbkp-dst",
        FoundPlace(status),
    )


def _fix(
    error: SyncErrorKind,
    refusal: RefusalKind = RefusalKind.OTHER,
    config_file: str | None = None,
    *,
    sent: bool = False,
    detail: str = "",
    look: FolderLook | None = None,
) -> str:
    sync = RcloneSyncConfig(
        slug="s",
        destination="cloud",
        source="data",
        path="",
        allow_remote=sent,
    )
    config = Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.local")},
        volumes={
            "v": RemoteVolume(slug="v", ssh_endpoint="nas", path="/v")
            if sent
            else LocalVolume(slug="v", path="/v"),
        },
        services={
            "cloud": RcloneService(
                slug="cloud",
                type="rclone",
                remote="photos",
                config_file=config_file,
                send_config_file=sent,
                credential_id="p" if sent else None,
            ),
        },
        sync_endpoints={"data": SyncEndpoint(slug="data", volume="v")},
        syncs={"s": sync},
    )
    console = Console(file=(out := StringIO()), width=400)
    for line in format_sync_error_fix(
        sync,
        error,
        TroubleshootContext(
            config=config,
            resolved_endpoints=resolve_all_endpoints(config),
            invocation=Invocation(),
            identity=IdentityFindings(
                (),
                LockUpdate(Lock(), services=(look,) if look is not None else ()),
            ),
        ),
        refusal_kind=refusal,
        service_refusal=detail,
    ):
        console.print(line)
    return out.getvalue()


def test_a_missing_remote_is_named() -> None:
    fix = _fix(SyncErrorKind.SERVICE_REFUSED, RefusalKind.REMOTE_MISSING)
    assert "no remote named photos" in fix
    assert "rclone listremotes" in fix


def test_another_refusal_is_left_to_rclone_to_explain() -> None:
    assert "rclone lsf --max-depth 1 photos:" in _fix(SyncErrorKind.SERVICE_REFUSED)


def test_a_missing_folder_is_to_be_found_again_or_created() -> None:
    fix = _fix(SyncErrorKind.SERVICE_REFUSED, RefusalKind.REMOTE_FOLDER_MISSING)
    assert "photos stands for does not exist" in fix
    assert "rclone mkdir photos:" in fix


@pytest.mark.parametrize(
    ("status", "problem", "command"),
    [
        (PlaceStatus.WITHOUT_ID, "photos: has no id yet", "init --sync s --dry-run"),
        (PlaceStatus.LOST_ID, "has an id in nbkp.lock, and none", "init --sync s"),
        (PlaceStatus.NOT_UNDERSTOOD, "does not understand", "init --sync s"),
        (PlaceStatus.ANOTHER, "not the one that the lock has", "lock --sync s"),
    ],
)
def test_a_folder_that_is_not_the_one_of_the_lock_is_to_be_looked_at(
    status: PlaceStatus,
    problem: str,
    command: str,
) -> None:
    fix = _fix(SyncErrorKind.SERVICE_ID_CONFLICT, look=_look(status))

    assert problem in fix
    assert f"nbkp {command}" in fix


def test_syncs_that_cannot_share_a_folder_have_two_ways_out() -> None:
    look = replace(
        _look(PlaceStatus.LOCKED),
        unshareable=((SyncSlug("other"), Sharing(SharingKind.OVERLAPPING, "a.jpg")),),
    )

    fix = _fix(SyncErrorKind.SERVICE_SHARED_UNSAFELY, look=look)

    assert "photos: is also the folder of other" in fix
    assert "'a.jpg' through, for example" in fix
    assert "unsafe-share-folder-with: [other]" in fix


@pytest.mark.parametrize(
    "refusal",
    [
        RefusalKind.REMOTE_MISSING,
        RefusalKind.REMOTE_FOLDER_MISSING,
        RefusalKind.OTHER,
    ],
)
def test_every_command_names_the_configuration(refusal: RefusalKind) -> None:
    fix = _fix(SyncErrorKind.SERVICE_REFUSED, refusal, "~/nbkp.conf")
    lines = [line.strip() for line in fix.splitlines()]
    commands = [
        line
        for line in lines
        if line.startswith("rclone ") and "no remote named" not in line
    ]
    assert commands
    assert all("--config ~/nbkp.conf" in command for command in commands)


def test_a_service_that_does_not_answer_is_to_be_listed() -> None:
    fix = _fix(SyncErrorKind.SERVICE_UNAVAILABLE)
    assert "rclone lsf --max-depth 1 photos:" in fix
    assert "MEGA" not in fix


def test_a_gateway_that_is_cut_off_is_not_to_be_listed() -> None:
    """It lists its folders all the same, which would only mislead."""
    fix = _fix(SyncErrorKind.SERVICE_UNAVAILABLE, RefusalKind.GATEWAY_CUT_OFF)
    assert "photos:" not in fix
    assert "https://g.api.mega.co.nz" in fix
    assert "MEGAcmd answers" in fix


@pytest.mark.parametrize(
    "error",
    [SyncErrorKind.SERVICE_REFUSED, SyncErrorKind.SERVICE_UNAVAILABLE],
)
def test_a_configuration_that_is_sent_is_changed_where_it_is(
    error: SyncErrorKind,
) -> None:
    """The host has no copy between two runs, so a command there would not find it."""
    fix = _fix(error, config_file="~/nbkp.conf", sent=True)
    assert "--config ~/nbkp.conf" in fix
    assert "ssh" not in fix


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        (RefusalKind.FILE_MISSING, "a.conf does not exist on this machine"),
        (RefusalKind.FILE_UNREADABLE, "a.conf cannot be read"),
        (RefusalKind.FILE_NOT_ENCRYPTED, "encryption set --config a.conf"),
        (RefusalKind.FILE_RENEWS_SIGN_IN, "lost with the copy: a.conf"),
    ],
)
def test_a_configuration_that_is_not_sent_has_a_fix(
    kind: RefusalKind,
    expected: str,
) -> None:
    fix = _fix(SyncErrorKind.CONFIG_FILE_REFUSED, kind, detail="a.conf")
    assert expected in fix


def test_a_remote_that_is_a_local_folder_becomes_a_sync_endpoint() -> None:
    fix = _fix(SyncErrorKind.SERVICE_LOCAL_FOLDER, detail="/mnt/usb/docs")
    assert "a folder of the host that runs the sync: /mnt/usb/docs." in fix
    assert "make the sync an rsync one" in fix
