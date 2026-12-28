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
    *,
    gateway: bool = False,
) -> str:
    sync = RcloneSyncConfig(slug="s", service="cloud", source="data", path="")
    config = Config(
        volumes={"v": LocalVolume(slug="v", path="/v")},
        services={
            "cloud": RcloneService(
                slug="cloud",
                type="rclone",
                remote="photos",
                gateway="megacmd" if gateway else None,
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


@pytest.mark.parametrize(
    "refusal",
    [RefusalKind.GATEWAY_FOLDER_MISSING, RefusalKind.GATEWAY_FOLDER_NOT_SERVED],
)
def test_an_address_the_gateway_does_not_serve_is_to_be_updated(
    refusal: RefusalKind,
) -> None:
    fix = _fix(SyncErrorKind.SERVICE_REFUSED, refusal, gateway=True)
    assert "mega-webdav" in fix
    assert "rclone config update photos 'url=<address>'" in fix


@pytest.mark.parametrize("gateway", [True, False])
def test_the_gateway_is_checked_when_nothing_answers(*, gateway: bool) -> None:
    fix = _fix(SyncErrorKind.SERVICE_UNAVAILABLE, gateway=gateway)
    assert "rclone lsf --max-depth 1 photos:" in fix
    assert ("mega-webdav" in fix) is gateway
