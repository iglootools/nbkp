"""Tests for the versions preflight asks of the programs that engines run."""

import subprocess
from pathlib import Path

import pytest

from nbkp.config import (
    CommandSyncConfig,
    Config,
    ForgeSyncConfig,
    GithubService,
    GitSyncConfig,
    LocalVolume,
    RcloneService,
    RcloneSyncConfig,
    RsyncSyncConfig,
    SyncConfig,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.preflight import SyncErrorKind
from nbkp.preflight.checks import check_all_syncs
from nbkp.preflight.status.result import PreflightResult
from nbkp.sync.testkit.seed import create_seed_sentinels
from nbkp.syncengine.engines import minimum_versions, required_programs
from nbkp.syncengine.versions import OutdatedProgram
from tests.fakes import FakeCommandRunner, completed
from tests.preflight.fake_hosts import FAILS, healthy_host, local_tools

_GIT = GitSyncConfig(
    slug="git",
    destination="c",
    repositories=["https://git.example.com/notes.git"],
)
_GITHUB = ForgeSyncConfig(
    slug="github",
    source="github",
    destination="c",
    owners=["octocat"],
)
_RCLONE = RcloneSyncConfig(slug="rclone", destination="cloud", source="a", path="x")
_COMMAND = CommandSyncConfig(slug="command", source="a", command=["git", "gc"])
_RSYNC = RsyncSyncConfig(slug="rsync", source="a", destination="b")


def _check(
    tmp_path: Path,
    run: FakeCommandRunner,
    *syncs: SyncConfig,
    with_services: bool = False,
) -> PreflightResult:
    config = Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path))},
        services={
            "github": GithubService(slug="github", type="github"),
            "cloud": RcloneService(slug="cloud", type="rclone", remote="cloud"),
        },
        sync_endpoints={
            slug: SyncEndpoint(slug=slug, volume="v", subdir=slug) for slug in "abc"
        },
        syncs={sync.slug: sync for sync in syncs},
    )
    create_seed_sentinels(config)
    return check_all_syncs(
        config,
        resolved_endpoints={},
        with_services=with_services,
        run=healthy_host(run),
        which=local_tools(),
        platform="linux",
    )


@pytest.mark.parametrize(
    ("sync", "program", "too_old", "minimum"),
    [
        (_GIT, "git", "2.8.6", "2.9"),
        (_GITHUB, "git", "2.8.6", "2.9"),
        (_RCLONE, "rclone", "1.45", "1.46"),
    ],
)
def test_too_old_a_program_blocks_its_sync_alone(
    tmp_path: Path,
    sync: SyncConfig,
    program: str,
    too_old: str,
    minimum: str,
) -> None:
    run = FakeCommandRunner().on(
        program,
        "--version",
        returns=completed(stdout=f"{program} version {too_old}\n"),
    )
    result = _check(tmp_path, run, sync, _RSYNC)

    status = result.sync_statuses[sync.slug]
    assert status.errors == [SyncErrorKind.ENGINE_TOOL_UNAVAILABLE]
    assert status.outdated_programs == (
        OutdatedProgram(name=program, version=too_old, minimum_version=minimum),
    )
    assert result.sync_statuses[SyncSlug("rsync")].active


def test_a_command_may_use_any_version(tmp_path: Path) -> None:
    run = FakeCommandRunner().on(
        "git",
        "--version",
        returns=completed(stdout="git version 2.8.6\n"),
    )
    result = _check(tmp_path, run, _GIT, _COMMAND)

    assert not result.sync_statuses[SyncSlug("git")].active
    assert result.sync_statuses[SyncSlug("command")].active


@pytest.mark.parametrize("answer", [FAILS, completed(stdout="git, of some kind\n")])
def test_a_version_that_cannot_be_read_blocks_nothing(
    tmp_path: Path,
    answer: subprocess.CompletedProcess[str],
) -> None:
    run = FakeCommandRunner().on("git", "--version", returns=answer)
    assert _check(tmp_path, run, _GIT).sync_statuses[SyncSlug("git")].active


@pytest.mark.parametrize(("version", "asked"), [("2.8.6", False), ("2.9.0", True)])
def test_the_service_is_only_asked_with_a_recent_enough_program(
    tmp_path: Path,
    version: str,
    *,
    asked: bool,
) -> None:
    run = FakeCommandRunner().on(
        "git",
        "--version",
        returns=completed(stdout=f"git version {version}\n"),
    )
    _check(tmp_path, run, _GIT, with_services=True)
    assert any("ls-remote" in " ".join(cmd) for cmd in run.commands) is asked


@pytest.mark.parametrize("sync", [_GIT, _GITHUB, _RCLONE, _COMMAND, _RSYNC])
def test_a_program_with_a_minimum_version_is_a_required_one(sync: SyncConfig) -> None:
    assert set(minimum_versions(sync)) <= set(required_programs(sync, Config()))
