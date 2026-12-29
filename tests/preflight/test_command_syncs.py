"""Tests for what preflight asks of a host where command syncs run."""

from collections.abc import Collection
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import (
    CommandSyncConfig,
    Config,
    CredentialProvider,
    LocalVolume,
    RsyncSyncConfig,
    SshEndpointSlug,
    SyncConfig,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.credentials import CredentialError, CredentialErrorKind, CredentialFn
from nbkp.policy import Strictness
from nbkp.preflight import (
    SshEndpointErrorKind,
    SyncErrorKind,
    SyncStatus,
    aborts_run,
    is_fatal,
)
from nbkp.preflight.checks import check_all_syncs, check_step_count
from nbkp.preflight.status.result import PreflightResult
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests.fakes import FakeCommandRunner
from tests.preflight.fake_hosts import FAILS, healthy_host, local_tools

_COMMAND = CommandSyncConfig(
    slug="command",
    source="a",
    command=["tool"],
    requires=["helper"],
)
_RSYNC = RsyncSyncConfig(slug="rsync", source="a", destination="b")


_CHECKED = _COMMAND.model_copy(update={"available_when": ["probe", "{source}"]})


def _config(tmp_path: Path, *syncs: SyncConfig) -> Config:
    config = Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path))},
        sync_endpoints={
            slug: SyncEndpoint(slug=slug, volume="v", subdir=slug) for slug in "ab"
        },
        syncs={sync.slug: sync for sync in syncs},
    )
    create_seed_sentinels(config)
    return config


def _check(
    tmp_path: Path,
    *syncs: SyncConfig,
    missing: Collection[str] = (),
    run: FakeCommandRunner | None = None,
) -> PreflightResult:
    return check_all_syncs(
        _config(tmp_path, *syncs),
        resolved_endpoints={},
        run=healthy_host(run),
        which=local_tools(missing=missing),
        platform="linux",
    )


def test_rsync_is_not_needed_where_only_commands_run(tmp_path: Path) -> None:
    result = _check(tmp_path, _COMMAND, missing={"rsync"})

    assert result.sync_statuses[SyncSlug("command")].active
    assert result.ssh_endpoint_statuses[SshEndpointSlug("localhost")].errors == []


def test_a_missing_rsync_blocks_the_rsync_sync_alone(tmp_path: Path) -> None:
    result = _check(tmp_path, _COMMAND, _RSYNC, missing={"rsync"})

    assert result.sync_statuses[SyncSlug("command")].active
    assert result.sync_statuses[SyncSlug("rsync")].errors == [
        SyncErrorKind.ENGINE_TOOL_UNAVAILABLE,
    ]
    assert result.ssh_endpoint_statuses[SshEndpointSlug("localhost")].errors == [
        SshEndpointErrorKind.RSYNC_NOT_FOUND,
    ]


def test_a_missing_program_blocks_the_command_sync_alone(tmp_path: Path) -> None:
    result = _check(tmp_path, _COMMAND, _RSYNC, missing={"helper"})

    status = result.sync_statuses[SyncSlug("command")]
    assert status.errors == [SyncErrorKind.ENGINE_TOOL_UNAVAILABLE]
    assert status.missing_programs == ("helper",)
    assert result.sync_statuses[SyncSlug("rsync")].active


def test_a_disabled_command_sync_needs_nothing(tmp_path: Path) -> None:
    disabled = _COMMAND.model_copy(update={"enabled": False})
    result = _check(tmp_path, disabled, _RSYNC, missing={"tool", "helper"})

    assert result.sync_statuses[SyncSlug("command")].errors == [SyncErrorKind.DISABLED]


def _availability_checks(run: FakeCommandRunner) -> list[list[str]]:
    return [cmd for cmd in run.commands if "probe" in cmd]


def test_a_sync_whose_service_does_not_answer_is_inactive(tmp_path: Path) -> None:
    run = FakeCommandRunner().on("sh", "-c", returns=FAILS)
    result = _check(tmp_path, _CHECKED, _RSYNC, run=run)

    status = result.sync_statuses[SyncSlug("command")]
    assert status.errors == [SyncErrorKind.SERVICE_UNAVAILABLE]
    assert status.is_expected_inactive()
    assert result.sync_statuses[SyncSlug("rsync")].active
    [check] = _availability_checks(run)
    assert check[-2:] == ["probe", f"{tmp_path}/a"]


def test_a_sync_whose_service_answers_is_active(tmp_path: Path) -> None:
    assert _check(tmp_path, _CHECKED).sync_statuses[SyncSlug("command")].active


@pytest.mark.parametrize(
    ("sync", "missing"),
    [
        (_CHECKED.model_copy(update={"enabled": False}), ()),
        (_CHECKED, ("tool",)),
        (_CHECKED, ("probe",)),
    ],
)
def test_a_sync_that_cannot_run_anyway_is_not_checked(
    tmp_path: Path,
    sync: CommandSyncConfig,
    missing: tuple[str, ...],
) -> None:
    run = FakeCommandRunner()
    result = _check(tmp_path, sync, missing=missing, run=run)

    assert _availability_checks(run) == []
    errors = result.sync_statuses[SyncSlug("command")].errors
    assert SyncErrorKind.SERVICE_UNAVAILABLE not in errors


def test_a_sync_with_an_absent_endpoint_is_not_checked(tmp_path: Path) -> None:
    config = _config(tmp_path, _CHECKED)
    (tmp_path / "a" / ".nbkp-src").unlink()
    run = FakeCommandRunner()

    result = check_all_syncs(
        config,
        resolved_endpoints={},
        run=healthy_host(run),
        which=local_tools(),
        platform="linux",
    )

    assert _availability_checks(run) == []
    assert result.sync_statuses[SyncSlug("command")].errors == [
        SyncErrorKind.SOURCE_ENDPOINT_INACTIVE,
    ]


@pytest.mark.parametrize("with_services", [True, False])
def test_the_step_count_matches_the_steps(
    tmp_path: Path,
    *,
    with_services: bool,
) -> None:
    config = _config(tmp_path, _CHECKED, _RSYNC)
    run = FakeCommandRunner()
    labels: list[str] = []

    check_all_syncs(
        config,
        on_check_start=labels.append,
        resolved_endpoints={},
        with_services=with_services,
        run=healthy_host(run),
        which=local_tools(),
        platform="linux",
    )

    assert ("sync:command" in labels) is with_services
    assert bool(_availability_checks(run)) is with_services
    assert check_step_count(
        config,
        resolved_endpoints={},
        with_services=with_services,
    ) == len(labels)


_WITH_CREDENTIALS = _COMMAND.model_copy(update={"credentials": {"A": "a", "B": "b"}})


def _retrieve_all_but(*missing: str) -> tuple[CredentialFn, list[str]]:
    """Return a credential function, and the list of the ids it was asked for."""
    asked: list[str] = []

    def credential_fn(credential_id: str) -> SecretStr:
        asked.append(credential_id)
        if credential_id in missing:
            raise CredentialError(CredentialErrorKind.NOT_FOUND)
        return SecretStr("secret")

    return credential_fn, asked


def _check_credentials(config: Config, credential_fn: CredentialFn) -> SyncStatus:
    result = check_all_syncs(
        config,
        resolved_endpoints={},
        credential_fn=credential_fn,
        run=healthy_host(),
        which=local_tools(),
        platform="linux",
    )
    return result.sync_statuses[SyncSlug("command")]


def test_a_missing_credential_blocks_the_sync_alone(tmp_path: Path) -> None:
    credential_fn, _ = _retrieve_all_but("b")

    status = _check_credentials(_config(tmp_path, _WITH_CREDENTIALS), credential_fn)

    assert status.errors == [SyncErrorKind.CREDENTIAL_UNAVAILABLE]
    assert status.missing_credentials == ("b",)
    assert is_fatal(status, Strictness.IGNORE_INACTIVE)
    assert not aborts_run(status, Strictness.IGNORE_INACTIVE)


def test_credentials_that_are_there_leave_the_sync_active(tmp_path: Path) -> None:
    credential_fn, asked = _retrieve_all_but()
    config = _config(tmp_path, _WITH_CREDENTIALS)
    assert _check_credentials(config, credential_fn).active
    assert asked == ["a", "b"]


def test_an_absent_endpoint_makes_a_missing_credential_no_problem_yet(
    tmp_path: Path,
) -> None:
    """It is still asked for, so that the store's approval does not wait."""
    config = _config(tmp_path, _WITH_CREDENTIALS)
    (tmp_path / "a" / ".nbkp-src").unlink()
    credential_fn, asked = _retrieve_all_but("a", "b")

    status = _check_credentials(config, credential_fn)

    assert status.errors == [SyncErrorKind.SOURCE_ENDPOINT_INACTIVE]
    assert asked == ["a", "b"]


def test_a_check_that_needs_no_secret_never_prompts(tmp_path: Path) -> None:
    """``available-when`` does not get the secrets of its command."""
    config = _config(tmp_path, _WITH_CREDENTIALS).model_copy(
        update={"credential_provider": CredentialProvider.PROMPT},
    )
    credential_fn, asked = _retrieve_all_but("a", "b")
    assert _check_credentials(config, credential_fn).active
    assert asked == []
