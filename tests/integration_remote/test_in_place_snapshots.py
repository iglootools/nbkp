"""Integration tests: in-place snapshots on the storage host, by each engine."""

import sys
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from nbkp.config import (
    DEFAULT_IN_PLACE_SNAPSHOTS_DIR,
    Config,
    InPlaceSnapshotEngine,
    LocalVolume,
    RemoteVolume,
    RsyncSyncConfig,
    SshEndpoint,
    SyncEndpoint,
    SyncSlug,
    VolumeInPlaceSnapshotsConfig,
)
from nbkp.preflight import DestinationEndpointErrorKind, check_all_syncs
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests._runtimes import Capability
from tests._storage_fixtures import (
    REMOTE_BTRFS_PATH,
    REMOTE_XFS_PATH,
    ssh_exec,
    ssh_run,
)
from tests._whole_runs import WholeRun, run_nbkp, run_script
from tests._zfs_helpers import ZfsPool, open_dataset

_T0 = datetime(2026, 3, 6, 14, 30, tzinfo=UTC)

type _OpenSource = Callable[
    [pytest.FixtureRequest, SshEndpoint, str | None],
    AbstractContextManager[str],
]
"""Makes a volume and the source in it, given the subdir of the source, ``None`` for the
whole volume. Returns the path of the volume."""

# A snapshot is read-only, and a subvolume is deleted after those in it.
_DELETE_SUBVOLUMES = """\
find "$1" -depth -inum 256 -type d | while IFS= read -r subvolume; do
    btrfs property set "$subvolume" ro false
    btrfs subvolume delete "$subvolume"
done
rm -rf "$1"
"""


@contextmanager
def _xfs(
    _: pytest.FixtureRequest,
    endpoint: SshEndpoint,
    subdir: str | None,
) -> Generator[str]:
    """Make a source that is an ordinary directory, deleted after each test."""
    volume = f"{REMOTE_XFS_PATH}/drive"
    ssh_run(endpoint, ["mkdir", "-p", f"{volume}/{subdir or ''}"])
    yield volume


@contextmanager
def _btrfs(
    _: pytest.FixtureRequest,
    endpoint: SshEndpoint,
    subdir: str | None,
) -> Generator[str]:
    """Make a source that is a subvolume."""
    with _btrfs_directory(endpoint) as directory:
        volume = f"{directory}/drive"
        if subdir is None:
            _create_subvolume(endpoint, volume)
        else:
            ssh_run(endpoint, ["mkdir", volume])
            _create_subvolume(endpoint, f"{volume}/{subdir}")
        yield volume


@contextmanager
def _btrfs_directory(endpoint: SshEndpoint) -> Generator[str]:
    """Make a directory on btrfs, and delete it with the subvolumes in it."""
    directory = f"{REMOTE_BTRFS_PATH}/sources"
    ssh_run(endpoint, ["mkdir", directory])
    try:
        yield directory
    finally:
        ssh_run(endpoint, ["sh", "-c", _DELETE_SUBVOLUMES, "sh", directory])


def _create_subvolume(endpoint: SshEndpoint, path: str) -> None:
    ssh_run(endpoint, ["btrfs", "subvolume", "create", path])


@contextmanager
def _zfs(
    request: pytest.FixtureRequest,
    endpoint: SshEndpoint,
    subdir: str | None,
) -> Generator[str]:
    """Make a source that is a dataset, in the one of the volume unless it is that."""
    pool, user = request.getfixturevalue("zfs_pool"), endpoint.user
    assert isinstance(pool, ZfsPool)
    assert user is not None
    with (
        open_dataset(pool, "drive", user=user) as volume,
        nullcontext()
        if subdir is None
        else open_dataset(pool, f"drive/{subdir}", user=user),
    ):
        yield volume


def _config(
    engine: InPlaceSnapshotEngine,
    endpoint: SshEndpoint,
    volume: str,
    subdir: str | None,
    backup: Path,
) -> Config:
    config = Config(
        ssh_endpoints={"test-server": endpoint},
        volumes={
            "drive": RemoteVolume(
                slug="drive",
                ssh_endpoint="test-server",
                path=volume,
                in_place_snapshots=VolumeInPlaceSnapshotsConfig(
                    engine=engine,
                    max_snapshots=2,
                ),
            ),
            "backup": LocalVolume(slug="backup", path=str(backup)),
        },
        sync_endpoints={
            "source": SyncEndpoint(slug="source", volume="drive", subdir=subdir),
            "copy": SyncEndpoint(slug="copy", volume="backup"),
        },
        syncs={
            "backup": RsyncSyncConfig(
                slug="backup",
                source="source",
                destination="copy",
            ),
        },
    ).with_in_place_snapshots()
    create_seed_sentinels(
        config,
        remote_exec=lambda _vol, command: ssh_run(endpoint, command),
    )
    return config


@pytest.mark.slow
@pytest.mark.parametrize("run", [run_nbkp, run_script])
@pytest.mark.parametrize("subdir", ["photos", None], ids=["a folder", "whole volume"])
@pytest.mark.parametrize(
    ("engine", "open_source"),
    [
        pytest.param("reflink", _xfs, id="reflink"),
        pytest.param("btrfs", _btrfs, id="btrfs"),
        pytest.param(
            "zfs",
            _zfs,
            id="zfs",
            marks=pytest.mark.needs(Capability.REMOTE_ZFS),
        ),
    ],
)
def test_each_run_backs_up_a_snapshot_and_keeps_it(
    engine: InPlaceSnapshotEngine,
    open_source: _OpenSource,
    subdir: str | None,
    run: WholeRun,
    *,
    request: pytest.FixtureRequest,
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
) -> None:
    backup = tmp_path / "backup"
    with open_source(request, storage_endpoint, subdir) as volume:
        config = _config(engine, storage_endpoint, volume, subdir, backup)
        resolved = resolve_all_endpoints(config)
        below = f"/{subdir}" if subdir is not None else ""

        # One more run than max-snapshots keeps, so that the last one prunes. rsync
        # skips a file of the same size and time, hence the different sizes.
        for day, content in enumerate(["one", "three", "fifteen"]):
            ssh_exec(storage_endpoint, f"printf {content} > {volume}{below}/data")
            failure = run(config, resolved, tmp_path, _T0 + timedelta(days=day))
            assert failure is None

        place = f"{volume}/{DEFAULT_IN_PLACE_SNAPSHOTS_DIR}{below}"
        versions = ssh_exec(
            storage_endpoint,
            f"cd {place} && cat snapshots/*/data latest/data",
        )
        assert versions.stdout == "threefifteenfifteen"
        # The backup holds the data, and not the in-place snapshots.
        assert {p.name for p in backup.iterdir()} - {".nbkp-vol", ".nbkp-dst"} == {
            "data",
        }
        assert (backup / "data").read_text() == "fifteen"


@pytest.mark.parametrize(
    ("nested", "expected"),
    [
        (False, DestinationEndpointErrorKind.FOLDER_NOT_BTRFS_SUBVOLUME),
        (True, DestinationEndpointErrorKind.FOLDER_HOLDS_FILESYSTEMS),
    ],
    ids=["a plain folder", "a subvolume inside"],
)
def test_preflight_refuses_what_btrfs_cannot_capture(
    tmp_path: Path,
    storage_endpoint: SshEndpoint,
    expected: DestinationEndpointErrorKind,
    *,
    nested: bool,
) -> None:
    with _btrfs_directory(storage_endpoint) as volume:
        if nested:
            _create_subvolume(storage_endpoint, f"{volume}/photos")
            _create_subvolume(storage_endpoint, f"{volume}/photos/phone")
        config = _config(
            "btrfs",
            storage_endpoint,
            volume,
            "photos",
            tmp_path / "backup",
        )

        result = check_all_syncs(
            config,
            resolved_endpoints=resolve_all_endpoints(config),
            platform=sys.platform,
        )

        status = result.sync_statuses[SyncSlug("snapshot-source")]
        assert status.destination_endpoint_status is not None
        assert expected in status.destination_endpoint_status.errors
