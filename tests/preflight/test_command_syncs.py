"""Tests for what preflight asks of a host where command syncs run."""

from pathlib import Path

from nbkp.config import (
    CommandSyncConfig,
    Config,
    LocalVolume,
    RsyncSyncConfig,
    SyncConfig,
    SyncEndpoint,
)
from nbkp.preflight import SshEndpointErrorKind, SyncErrorKind
from nbkp.preflight.checks import check_all_syncs
from nbkp.preflight.status.result import PreflightResult
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests.preflight.fake_hosts import healthy_host, local_tools

_COMMAND = CommandSyncConfig(
    slug="command",
    source="a",
    command=["tool"],
    requires=["helper"],
)
_RSYNC = RsyncSyncConfig(slug="rsync", source="a", destination="b")


def _check(tmp_path: Path, *syncs: SyncConfig, missing: set[str]) -> PreflightResult:
    config = Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path))},
        sync_endpoints={
            slug: SyncEndpoint(slug=slug, volume="v", subdir=slug) for slug in "ab"
        },
        syncs={sync.slug: sync for sync in syncs},
    )
    create_seed_sentinels(config)
    return check_all_syncs(
        config,
        resolved_endpoints={},
        run=healthy_host(),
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
