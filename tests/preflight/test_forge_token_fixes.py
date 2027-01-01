"""Tests for what troubleshoot says about the token of a forge sync."""

from io import StringIO

import pytest
from rich.console import Console

from nbkp.cliwiring.invocation import Invocation
from nbkp.config import (
    Config,
    ForgeService,
    ForgeSyncConfig,
    GithubService,
    GitlabService,
    LocalVolume,
    SyncEndpoint,
)
from nbkp.preflight.output import TroubleshootContext
from nbkp.preflight.output.remediation.sync import format_sync_error_fix
from nbkp.preflight.status.sync import SyncErrorKind


def _fix(
    credential_id: str | None,
    error: SyncErrorKind,
    service_type: type[ForgeService] = GithubService,
) -> str:
    sync = ForgeSyncConfig(
        slug="repos",
        service="hub",
        owners=["me"],
        destination="mirrors",
    )
    config = Config(
        volumes={"v": LocalVolume(slug="v", path="/v")},
        services={
            "hub": service_type.model_validate(
                {
                    "slug": "hub",
                    "type": "github" if service_type is GithubService else "gitlab",
                    "credential_id": credential_id,
                },
            ),
        },
        sync_endpoints={"mirrors": SyncEndpoint(slug="mirrors", volume="v")},
        syncs={"repos": sync},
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
        missing_credentials=config.credential_ids_of(sync),
    ):
        console.print(line)
    return out.getvalue()


@pytest.mark.parametrize(
    ("credential_id", "error", "expected"),
    [
        (
            "token",
            SyncErrorKind.CREDENTIAL_UNAVAILABLE,
            "nbkp reads GH_TOKEN or GITHUB_TOKEN in the environment",
        ),
        ("token", SyncErrorKind.SERVICE_REFUSED, "keyring set nbkp token"),
        (
            None,
            SyncErrorKind.SERVICE_REFUSED,
            "the one in GH_TOKEN or GITHUB_TOKEN in the environment",
        ),
        (
            "token",
            SyncErrorKind.CREDENTIAL_UNAVAILABLE,
            "gh auth login --hostname github.com",
        ),
        (
            None,
            SyncErrorKind.SERVICE_REFUSED,
            "gh auth login --hostname github.com",
        ),
    ],
)
def test_the_fix_says_where_the_token_comes_from(
    credential_id: str | None,
    error: SyncErrorKind,
    expected: str,
) -> None:
    assert expected in _fix(credential_id, error)


@pytest.mark.parametrize("credential_id", ["token", None])
def test_the_fix_has_the_page_that_creates_a_token(credential_id: str | None) -> None:
    fix = _fix(credential_id, SyncErrorKind.SERVICE_REFUSED, GitlabService)
    assert (
        "https://gitlab.com/-/user_settings/personal_access_tokens"
        "?name=nbkp&scopes=read_api"
    ) in fix
