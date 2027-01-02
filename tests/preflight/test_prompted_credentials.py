"""Tests for asking a person for the secrets that the checks of services need."""

from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.cliwiring.preflight import check_all_with_progress
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import (
    Config,
    CredentialId,
    CredentialProvider,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.preflight import SyncErrorKind
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests.fakes import completed
from tests.preflight.fake_hosts import healthy_host, local_tools


def _config(tmp_path: Path) -> Config:
    config = Config(
        credential_provider=CredentialProvider.PROMPT,
        volumes={
            slug: LocalVolume(slug=slug, path=str(tmp_path / slug)) for slug in "ab"
        },
        services={
            f"cloud-{slug}": RcloneService(
                slug=f"cloud-{slug}",
                type="rclone",
                remote="cloud",
                credential_id=f"password-{slug}",
            )
            for slug in "ab"
        },
        sync_endpoints={slug: SyncEndpoint(slug=slug, volume=slug) for slug in "ab"},
        syncs={
            slug: RcloneSyncConfig(
                slug=slug,
                source=slug,
                destination=f"cloud-{slug}",
                path=slug,
            )
            for slug in "ab"
        },
    )
    create_seed_sentinels(config)
    return config


@pytest.mark.parametrize("use_progress", [True, False])
def test_only_the_password_of_a_sync_that_can_run_is_asked_for(
    tmp_path: Path,
    *,
    use_progress: bool,
) -> None:
    """Without it nbkp could not ask the service, and would take it for ready."""
    config = _config(tmp_path)
    (tmp_path / "b" / ".nbkp-src").unlink()
    asked: list[str] = []

    def credential_fn(credential_id: CredentialId) -> SecretStr:
        asked.append(credential_id)
        return SecretStr("secret")

    result = check_all_with_progress(
        config,
        use_progress=use_progress,
        resolved_endpoints={},
        credential_fn=credential_fn,
        runtime=Runtime(
            platform="linux",
            run=healthy_host().on(
                "sh",
                returns=completed(1, stderr="dial tcp: offline"),
            ),
            which=local_tools(),
        ),
    )

    assert {*asked} == {"password-a"}
    assert result.sync_statuses[SyncSlug("a")].errors == [
        SyncErrorKind.SERVICE_UNAVAILABLE,
    ]
