"""Tests for what preflight asks of a host where command syncs run."""

from collections.abc import Collection
from pathlib import Path

import pytest

from nbkp.config import (
    CommandSyncConfig,
    Config,
    LocalVolume,
    RsyncSyncConfig,
    SyncConfig,
    SyncEndpoint,
)
from nbkp.preflight import SshEndpointErrorKind, SyncErrorKind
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

    assert result.sync_statuses["command"].active
    assert result.ssh_endpoint_statuses["localhost"].errors == []


def test_a_missing_rsync_blocks_the_rsync_sync_alone(tmp_path: Path) -> None:
    result = _check(tmp_path, _COMMAND, _RSYNC, missing={"rsync"})

    assert result.sync_statuses["command"].active
    assert result.sync_statuses["rsync"].errors == [
        SyncErrorKind.ENGINE_TOOL_UNAVAILABLE,
    ]
    assert result.ssh_endpoint_statuses["localhost"].errors == [
        SshEndpointErrorKind.RSYNC_NOT_FOUND,
    ]


def test_a_missing_program_blocks_the_command_sync_alone(tmp_path: Path) -> None:
    result = _check(tmp_path, _COMMAND, _RSYNC, missing={"helper"})

    status = result.sync_statuses["command"]
    assert status.errors == [SyncErrorKind.ENGINE_TOOL_UNAVAILABLE]
    assert status.missing_programs == ("helper",)
    assert result.sync_statuses["rsync"].active


def test_a_disabled_command_sync_needs_nothing(tmp_path: Path) -> None:
    disabled = _COMMAND.model_copy(update={"enabled": False})
    result = _check(tmp_path, disabled, _RSYNC, missing={"tool", "helper"})

    assert result.sync_statuses["command"].errors == [SyncErrorKind.DISABLED]


def _availability_checks(run: FakeCommandRunner) -> list[list[str]]:
    return [cmd for cmd in run.commands if "probe" in cmd]


def test_a_sync_whose_service_does_not_answer_is_inactive(tmp_path: Path) -> None:
    run = FakeCommandRunner().on("sh", "-c", returns=FAILS)
    result = _check(tmp_path, _CHECKED, _RSYNC, run=run)

    status = result.sync_statuses["command"]
    assert status.errors == [SyncErrorKind.SERVICE_UNAVAILABLE]
    assert status.is_expected_inactive()
    assert result.sync_statuses["rsync"].active
    [check] = _availability_checks(run)
    assert check[-2:] == ["probe", f"{tmp_path}/a"]


def test_a_sync_whose_service_answers_is_active(tmp_path: Path) -> None:
    assert _check(tmp_path, _CHECKED).sync_statuses["command"].active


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
    errors = result.sync_statuses["command"].errors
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
    assert result.sync_statuses["command"].errors == [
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
