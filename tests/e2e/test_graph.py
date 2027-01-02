"""
End-to-end test: what the demo backs up with every part, in one graph.

The chain of rsync syncs on an encrypted volume and through a bastion, and with it
git repositories, a forge, a database, an S3 server, repositories of restic and Borg, a
command and drives: one plugged in, one missing, and another drive in the place of a
third.
"""

import json
import sys
from collections.abc import Generator
from datetime import UTC, datetime
from itertools import product
from pathlib import Path

import pytest

from nbkp.backup.pipeline import PipelineResult, run_backup
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import (
    DEFAULT_IN_PLACE_SNAPSHOTS_DIR,
    Config,
    CredentialProvider,
    SshEndpoint,
    SyncSlug,
)
from nbkp.demo.graph import (
    BORG_REPOSITORY,
    DATABASE,
    DRIVE_MISSING,
    DRIVE_PLUGGED_IN,
    DRIVE_WRONG,
    PACKAGES_FILE,
    RCLONE_CONFIG,
    REPOSITORIES,
    RESTIC_REPOSITORY,
    S3_BUCKET,
    S3_REMOTE,
    SERVICES_ON_BTRFS,
    SERVICES_ON_XFS,
    WRONG_DRIVE_PATH,
    GraphPart,
    extend_chain_config,
    without_wrong_drive,
)
from nbkp.demo.hosts import (
    create_borg_repository,
    create_drives,
    create_restic_repository,
    mix_up_drives,
    plug_in_missing_drive,
    start_database_server,
    start_forgejo,
    start_git_server,
    start_s3_server,
)
from nbkp.demo.seed import (
    DEMO_CREDENTIAL_COMMAND,
    mark_cloud_folders,
    volumes_mounted,
)
from nbkp.lockfile import LOCK_FILE
from nbkp.policy import Strictness
from nbkp.preflight import VolumeErrorKind
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import BORG_PASSWORD, RESTIC_PASSWORD
from nbkp.remote.testkit.docker import forgejo_url
from nbkp.remote.testkit.throwaway import remove_disk
from nbkp.sync import RunOptions, SyncOutcome
from nbkp.sync.testkit.seed import build_chain_config
from tests._runtime import Capability
from tests._storage_fixtures import ssh_run
from tests.e2e._pipeline_helpers import assert_chain_results, setup_chain

pytestmark = pytest.mark.needs(
    Capability.THROWAWAY_DISKS,
    Capability.REMOTE_S3,
    Capability.REMOTE_FORGEJO,
)

_TO_MISSING, _TO_WRONG = (
    SyncSlug(f"copy-to-{drive}") for drive in (DRIVE_MISSING, DRIVE_WRONG)
)
_FILES = {"document.pdf", "photo.jpg", "sample.txt"}


@pytest.fixture
def graph(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    bastion_endpoint: SshEndpoint,
    proxied_ssh_endpoint: SshEndpoint,
    luks_uuid: str,
) -> Generator[Config]:
    """Return the config with every part, whose servers run and drives are made."""
    chain = build_chain_config(
        tmp_path,
        bastion_endpoint,
        proxied_ssh_endpoint,
        luks_uuid=luks_uuid,
        credential_provider=CredentialProvider.COMMAND,
        credential_command=DEMO_CREDENTIAL_COMMAND,
    )
    start_git_server(storage_endpoint)
    start_forgejo(storage_endpoint)
    start_s3_server(storage_endpoint)
    start_database_server(storage_endpoint)
    create_restic_repository(storage_endpoint)
    create_borg_repository(storage_endpoint)
    try:
        yield extend_chain_config(
            chain,
            [*GraphPart],
            drives=create_drives(storage_endpoint),
            forge_url=forgejo_url(storage_endpoint),
        ).with_in_place_snapshots()
    finally:
        for drive in (DRIVE_PLUGGED_IN, DRIVE_MISSING, DRIVE_WRONG):
            remove_disk(storage_endpoint, drive)


def _run(config: Config, tmp_path: Path, *only: SyncSlug) -> PipelineResult:
    """Run a backup, which must not fail, though some of its syncs may be skipped."""
    pipeline = run_backup(
        config,
        RunOptions(
            clock=lambda: datetime.now(UTC),
            platform=sys.platform,
            strictness=Strictness.IGNORE_INACTIVE,
            resolved_endpoints=resolve_all_endpoints(config),
            only_syncs=[*only] or None,
        ),
        Runtime(environ={"XDG_STATE_HOME": str(tmp_path / "state")}),
        lock_file=tmp_path / LOCK_FILE,
    ).pipeline
    assert not pipeline.has_preflight_errors, pipeline.preflight
    assert not pipeline.has_sync_failures, [
        r for r in pipeline.results if not r.success
    ]
    return pipeline


def _list(endpoint: SshEndpoint, path: str) -> set[str]:
    """Return the names in *path*, without nbkp's own."""
    return {
        name
        for name in ssh_run(endpoint, ["ls", "-A", path]).stdout.splitlines()
        if not name.startswith(".nbkp-")
    }


def _assert_services_backed_up(endpoint: SshEndpoint) -> None:
    """Check the latest in-place snapshots, which come from what the syncs wrote."""
    snapshots = f"{SERVICES_ON_BTRFS}/{DEFAULT_IN_PLACE_SNAPSHOTS_DIR}"
    by_address = f"{snapshots}/repositories/latest/127.0.0.1"
    by_owner = f"{snapshots}/forge/latest"
    assert _list(endpoint, by_owner) == {f"{name}.git" for name in REPOSITORIES}
    for name, mirrors in product(REPOSITORIES, (by_address, by_owner)):
        mirror = f"{mirrors}/{name}.git"
        log = ssh_run(endpoint, ["git", "-C", mirror, "log", "--format=%s", "main"])
        assert log.stdout.splitlines() == [f"Describe {name}", f"Start {name}"]
        tags = ssh_run(endpoint, ["git", "-C", mirror, "tag"])
        assert tags.stdout.split() == ["v1"]
    dumps = f"{SERVICES_ON_XFS}/{DEFAULT_IN_PLACE_SNAPSHOTS_DIR}/databases"
    dump = f"{dumps}/latest/{DATABASE}.dump"
    restored = ssh_run(endpoint, ["pg_restore", "--file=-", dump])
    assert "Test a restore" in restored.stdout
    packages = f"{snapshots}/packages/latest/{PACKAGES_FILE}"
    assert "dpkg\t" in ssh_run(endpoint, ["cat", packages]).stdout


def _assert_uploaded(endpoint: SshEndpoint) -> None:
    """Ask the S3 server what it has, and not its directory."""
    listing = ssh_run(
        endpoint,
        [
            *("rclone", "--config", f"/home/testuser/{RCLONE_CONFIG}"),
            *("lsf", "--recursive", "--files-only", f"{S3_REMOTE}:{S3_BUCKET}"),
        ],
    )
    assert {*listing.stdout.splitlines()} == {
        *(f"files/{name}" for name in _FILES),
        "files/.nbkp-dst",
        "databases/.nbkp-dst",
        "databases/roles.sql",
        f"databases/{DATABASE}.dump",
    }


def _assert_in_restic(endpoint: SshEndpoint) -> None:
    """Check that each sync made a snapshot of its files, and that restic reads them."""
    restic = [
        *("env", f"RESTIC_PASSWORD={RESTIC_PASSWORD}"),
        *("restic", "--repo", RESTIC_REPOSITORY),
    ]
    listing = ssh_run(endpoint, [*restic, "snapshots", "--json"])
    contents = [
        {
            Path(node["path"]).name
            for line in ssh_run(
                endpoint,
                [*restic, "ls", "--json", snapshot["id"]],
            ).stdout.splitlines()
            if (node := json.loads(line)).get("type") == "file"
        }
        for snapshot in json.loads(listing.stdout)
    ]
    assert len(contents) == 2
    assert _FILES in contents
    assert {f"{DATABASE}.dump", "roles.sql"} in contents
    ssh_run(endpoint, [*restic, "check", "--read-data"])


def _assert_in_borg(endpoint: SshEndpoint) -> None:
    """Check that each sync made an archive of its files, and that Borg reads them."""
    borg = [
        *("env", f"BORG_PASSPHRASE={BORG_PASSWORD}"),
        *("borg", "--repo", BORG_REPOSITORY),
    ]
    contents = {
        name: {
            Path(item["path"]).name
            for line in ssh_run(
                endpoint,
                [*borg, "list", name, "--json-lines"],
            ).stdout.splitlines()
            if (item := json.loads(line))["mode"].startswith("-")
        }
        for name in ("back-up-files-to-borg", "back-up-databases-to-borg")
    }
    assert contents == {
        "back-up-files-to-borg": _FILES,
        "back-up-databases-to-borg": {f"{DATABASE}.dump", "roles.sql"},
    }
    ssh_run(endpoint, [*borg, "check", "--verify-data"])


@pytest.mark.slow
def test_every_kind_of_sync_runs_in_one_graph_without_the_drives_that_are_not_there(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    graph: Config,
) -> None:
    seedable = without_wrong_drive(graph)
    resolved = resolve_all_endpoints(seedable)
    with volumes_mounted(seedable, resolved) as mounted:
        src = setup_chain(mounted, tmp_path, resolved)
        mark_cloud_folders(mounted, resolved)
    assert mix_up_drives(storage_endpoint).success

    pipeline = _run(graph, tmp_path)

    outcomes = {result.sync_slug: result.outcome for result in pipeline.results}
    skipped = {_TO_MISSING, _TO_WRONG}
    assert outcomes == {
        slug: SyncOutcome.SKIPPED if slug in skipped else SyncOutcome.SUCCESS
        for slug in graph.syncs
    }
    volumes = pipeline.preflight.volume_statuses
    assert {
        slug: status.errors for slug, status in volumes.items() if status.errors
    } == {
        DRIVE_MISSING: [VolumeErrorKind.DEVICE_NOT_PRESENT],
        DRIVE_WRONG: [VolumeErrorKind.SENTINEL_NOT_FOUND],
    }
    assert _list(storage_endpoint, WRONG_DRIVE_PATH) == {"lost+found"}
    _assert_services_backed_up(storage_endpoint)
    _assert_uploaded(storage_endpoint)
    _assert_in_restic(storage_endpoint)
    _assert_in_borg(storage_endpoint)

    plug_in_missing_drive(storage_endpoint)
    [caught_up] = _run(graph, tmp_path, _TO_MISSING).results

    assert caught_up.outcome is SyncOutcome.SUCCESS
    with volumes_mounted(seedable, resolved) as mounted:
        assert_chain_results(src, tmp_path, mounted, storage_endpoint, resolved)
        for drive in (DRIVE_PLUGGED_IN, DRIVE_MISSING):
            path = f"{mounted.volumes[drive].path}/files"
            assert _list(storage_endpoint, path) == _FILES
        drive_path = mounted.volumes[DRIVE_PLUGGED_IN].path
        for mirrors in ("repositories/127.0.0.1", "forge"):
            assert _list(storage_endpoint, f"{drive_path}/{mirrors}") == {
                f"{name}.git" for name in REPOSITORIES
            }
        assert _list(storage_endpoint, f"{drive_path}/packages") == {PACKAGES_FILE}
