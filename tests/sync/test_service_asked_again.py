"""Tests for asking the service of a sync again just before the sync runs."""

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    CredentialId,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.credentials import CredentialError, CredentialErrorKind
from nbkp.preflight import SyncErrorKind, SyncStatus
from nbkp.sync import SyncResult
from nbkp.sync.results import SyncFailureKind, SyncOutcome, SyncWarningKind
from nbkp.sync.testkit.seed import create_seed_sentinels
from nbkp.syncengine.process import (
    NO_FILES,
    NO_SECRETS,
    Secrets,
    SentFiles,
    StopMethod,
)
from tests.fakes import FakeCommandRunner, completed
from tests.rclone_config import sentinel_of
from tests.sync.runner_helpers import active_src_ep_status, run_syncs

_READY = completed(stdout=sentinel_of("a"))
_OFFLINE = completed(1, stderr="dial tcp: lookup cloud.example.com: no such host")
_EXPIRED = completed(1, stderr="2026/12/24 13:05:40 NOTICE: token expired")


def _config(tmp_path: Path, credential_id: str | None = None) -> Config:
    config = Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path))},
        services={
            "cloud": RcloneService(
                slug="cloud",
                type="rclone",
                remote="cloud",
                credential_id=credential_id,
            ),
        },
        sync_endpoints={
            slug: SyncEndpoint(slug=slug, volume="v", subdir=slug) for slug in "ab"
        },
        syncs={
            slug: RcloneSyncConfig(
                slug=slug,
                destination="cloud",
                source=slug,
                path=slug,
            )
            for slug in "ab"
        },
    )
    create_seed_sentinels(config)
    return config


def _run(
    config: Config,
    service: FakeCommandRunner,
    *,
    dry_run: bool = False,
    **options: object,
) -> tuple[list[SyncResult], int]:
    """Run two syncs that preflight found active, and count the transfers."""
    transfers: list[list[str]] = []

    def transfer(
        cmd: list[str],
        on_output: Callable[[str], None] | None,  # noqa: ARG001 -- ProcessRunner's
        *,
        stop: StopMethod,  # noqa: ARG001 -- likewise
        secrets: Secrets = NO_SECRETS,  # noqa: ARG001 -- likewise
        files: SentFiles = NO_FILES,  # noqa: ARG001 -- likewise
    ) -> subprocess.CompletedProcess[str]:
        transfers.append(cmd)
        return completed()

    statuses = {
        SyncSlug(slug): SyncStatus(
            slug=slug,
            config=sync,
            source_endpoint_status=active_src_ep_status(config, sync),
            destination_endpoint_status=None,
            errors=[],
        )
        for slug, sync in config.syncs.items()
    }
    results = run_syncs(
        config,
        statuses,
        run_command=service,
        run_process=transfer,
        dry_run=dry_run,
        **options,
    )
    return results, len(transfers)


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_connection_lost_between_two_syncs_skips_the_second(
    tmp_path: Path,
    *,
    dry_run: bool,
) -> None:
    service = FakeCommandRunner().on("sh", returns=[_READY, _OFFLINE])

    [first, second], transfers = _run(_config(tmp_path), service, dry_run=dry_run)

    assert first.outcome is SyncOutcome.SUCCESS
    assert second.outcome is SyncOutcome.SKIPPED
    assert second.failure is SyncFailureKind.INACTIVE
    assert second.preflight_errors == (SyncErrorKind.SERVICE_UNAVAILABLE,)
    assert transfers == 1


def test_a_service_that_starts_to_refuse_is_an_error_that_says_why(
    tmp_path: Path,
) -> None:
    service = FakeCommandRunner().on("sh", returns=[_READY, _EXPIRED, _EXPIRED])

    [_, second], transfers = _run(_config(tmp_path), service)

    assert second.failure is SyncFailureKind.PREFLIGHT
    assert second.preflight_errors == (SyncErrorKind.SERVICE_REFUSED,)
    assert second.service_refusal == "token expired"
    assert transfers == 1


@pytest.mark.parametrize(
    ("said", "detail"),
    [(completed(), ""), (completed(stdout=sentinel_of("b")), "b")],
)
def test_a_folder_that_is_not_marked_for_a_sync_is_not_written_to(
    tmp_path: Path,
    said: subprocess.CompletedProcess[str],
    detail: str,
) -> None:
    service = FakeCommandRunner().on("sh", returns=said)

    [first, _], _ = _run(_config(tmp_path), service)

    assert first.failure is SyncFailureKind.PREFLIGHT
    assert first.preflight_errors == (SyncErrorKind.SERVICE_FOLDER_NOT_MARKED,)
    assert first.service_refusal == detail


def test_a_dry_run_warns_about_a_folder_that_is_not_marked(tmp_path: Path) -> None:
    service = FakeCommandRunner().on("sh", returns=completed(stdout=sentinel_of("a")))

    [marked, other], transfers = _run(_config(tmp_path), service, dry_run=True)

    assert transfers == 2
    assert marked.warnings == ()
    assert other.success
    assert [w.kind for w in other.warnings] == [SyncWarningKind.FOLDER_NOT_MARKED]


def _sharing(config: Config, *declared: str) -> Config:
    """Return *config* with the sync ``a`` that declares it can share with others."""
    declaring = config.syncs[SyncSlug("a")].model_copy(
        update={"unsafe_share_folder_with": [*map(SyncSlug, declared)]},
    )
    return config.model_copy(update={"syncs": {**config.syncs, "a": declaring}})


_SHARED = completed(stdout=sentinel_of("a", "b"))


def test_two_syncs_that_write_the_same_files_do_not_share_a_folder(
    tmp_path: Path,
) -> None:
    service = FakeCommandRunner().on("sh", returns=_SHARED)

    results, transfers = _run(_config(tmp_path), service)

    assert transfers == 0
    assert [r.service_refusal for r in results] == ["b", "a"]


def test_a_folder_shared_unsafely_is_a_warning_of_each_run(tmp_path: Path) -> None:
    service = FakeCommandRunner().on("sh", returns=_SHARED)

    results, transfers = _run(_sharing(_config(tmp_path), "b"), service)

    assert transfers == 2
    assert all(r.success for r in results)
    assert [(w.kind, w.other_sync) for r in results for w in r.warnings] == [
        (SyncWarningKind.FOLDER_OVERLAP, "b"),
        (SyncWarningKind.FOLDER_OVERLAP, "a"),
    ]


def test_what_is_declared_and_not_known_to_be_wrong_has_no_warning(
    tmp_path: Path,
) -> None:
    """The other sync is that of another machine."""
    shared = completed(stdout=sentinel_of("a", "elsewhere"))
    service = FakeCommandRunner().on("sh", returns=shared)

    [first, _], _ = _run(_sharing(_config(tmp_path), "elsewhere"), service)

    assert first.success
    assert first.warnings == ()


def test_a_missing_credential_is_left_to_the_sync_to_report(tmp_path: Path) -> None:
    def no_credential(credential_id: CredentialId) -> None:
        raise CredentialError(
            CredentialErrorKind.NOT_FOUND,
            credential_id=credential_id,
        )

    results, transfers = _run(
        _config(tmp_path, "password"),
        FakeCommandRunner(),
        credential_fn=no_credential,
    )

    assert [r.failure for r in results] == [SyncFailureKind.CREDENTIAL] * 2
    assert transfers == 0
