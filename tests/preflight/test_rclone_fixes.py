"""Tests for what troubleshoot says about the service of an rclone sync."""

from io import StringIO

import pytest
from rich.console import Console

from nbkp.cliwiring.invocation import Invocation
from nbkp.config import (
    Config,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    SyncEndpoint,
)
from nbkp.preflight.output import TroubleshootContext
from nbkp.preflight.output.remediation.sync import format_sync_error_fix
from nbkp.preflight.status.sync import SyncErrorKind
from nbkp.syncengine.service import RefusalKind


def _fix(
    error: SyncErrorKind,
    refusal: RefusalKind = RefusalKind.OTHER,
    config_file: str | None = None,
) -> str:
    sync = RcloneSyncConfig(slug="s", service="cloud", source="data", path="")
    config = Config(
        volumes={"v": LocalVolume(slug="v", path="/v")},
        services={
            "cloud": RcloneService(
                slug="cloud",
                type="rclone",
                remote="photos",
                config_file=config_file,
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
            resolved_endpoints={},
            invocation=Invocation(),
        ),
        refusal_kind=refusal,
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
