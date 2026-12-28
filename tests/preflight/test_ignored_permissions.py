"""Preflight ignores permissions only where the volume's host is sure of it."""

from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    RsyncOptions,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.hostengine.engines import KEEPS_NO_PERMISSIONS_SCRIPT
from nbkp.preflight import DestinationEndpointWarningKind, SyncStatus
from nbkp.preflight.checks import check_all_syncs
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests.fakes import FakeCommandRunner
from tests.preflight.fake_hosts import FAILS, healthy_host, local_tools

_NOT_KEPT = DestinationEndpointWarningKind.PERMISSIONS_NOT_KEPT
_IGNORED = DestinationEndpointWarningKind.PERMISSIONS_IGNORED
_SCRIPT = ("sh", "-c", KEEPS_NO_PERMISSIONS_SCRIPT)


def _config(tmp_path: Path, extra_options: list[str], *, remote: bool) -> Config:
    dst = tmp_path / "dst"
    config = Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.example.com")},
        volumes={
            "src": LocalVolume(slug="src", path=str(tmp_path / "src")),
            "dst": RemoteVolume(slug="dst", ssh_endpoint="nas", path=str(dst))
            if remote
            else LocalVolume(slug="dst", path=str(dst)),
        },
        sync_endpoints={
            "src": SyncEndpoint(slug="src", volume="src"),
            "dst": SyncEndpoint(
                slug="dst",
                volume="dst",
                snapshots=SnapshotsConfig(engine="hard-link"),
            ),
        },
        syncs={
            "backup": RsyncSyncConfig(
                slug="backup",
                source="src",
                destination="dst",
                rsync_options=RsyncOptions(extra_options=extra_options),
            ),
        },
    )
    create_seed_sentinels(config)
    return config


def _check(
    tmp_path: Path,
    run: FakeCommandRunner,
    extra_options: list[str] | None = None,
    *,
    remote: bool = False,
) -> tuple[SyncStatus, list[DestinationEndpointWarningKind], list[str]]:
    """Return the sync's status, its warnings and its extra rsync options."""
    config = _config(tmp_path, extra_options or [], remote=remote)
    status = check_all_syncs(
        config,
        resolved_endpoints=resolve_all_endpoints(config),
        run=healthy_host(run),
        which=local_tools(),
        platform="linux",
    ).sync_statuses[SyncSlug("backup")]
    assert status.destination_endpoint_status is not None
    assert isinstance(status.config, RsyncSyncConfig)
    return (
        status,
        status.destination_endpoint_status.warnings,
        status.config.rsync_options.extra_options,
    )


def _asked(run: FakeCommandRunner) -> bool:
    return bool(run.commands_starting_with(*_SCRIPT))


# A probe that no rule answers succeeds: the sentinel is executable, and the host sure.


@pytest.mark.parametrize("remote", [False, True])
def test_the_sync_does_without_where_the_host_is_sure(
    tmp_path: Path,
    *,
    remote: bool,
) -> None:
    run = FakeCommandRunner()
    status, warnings, options = _check(tmp_path, run, ["--stats"], remote=remote)
    assert status.active
    assert warnings == [_IGNORED]
    # First, so that the user's own come after it, and win.
    assert options == ["--no-perms", "--stats"]


@pytest.mark.parametrize("remote", [False, True])
def test_any_other_host_only_gets_a_warning(tmp_path: Path, *, remote: bool) -> None:
    run = FakeCommandRunner().on(*_SCRIPT, returns=FAILS)
    _, warnings, options = _check(tmp_path, run, remote=remote)
    assert (warnings, options) == ([_NOT_KEPT], [])


def test_the_host_is_not_asked_when_permissions_are_kept(tmp_path: Path) -> None:
    run = FakeCommandRunner().on("test", "-x", returns=FAILS)
    _, warnings, options = _check(tmp_path, run)
    assert (warnings, options) == ([], [])
    assert not _asked(run)


@pytest.mark.parametrize(
    ("option", "expected"),
    [("--perms", [_NOT_KEPT]), ("--no-perms", [])],
)
def test_extra_options_decide(
    tmp_path: Path,
    option: str,
    expected: list[DestinationEndpointWarningKind],
) -> None:
    run = FakeCommandRunner()
    _, warnings, options = _check(tmp_path, run, [option])
    assert (warnings, options) == (expected, [option])
    assert not _asked(run)
