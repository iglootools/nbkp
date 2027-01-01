"""Integration tests: in-place snapshots, by each engine, on a real filesystem."""

import getpass
import subprocess
import sys
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from datetime import timedelta
from pathlib import Path

import pytest

from nbkp.config import (
    DEFAULT_IN_PLACE_SNAPSHOTS_DIR,
    Config,
    InPlaceSnapshotEngine,
    LocalVolume,
    RetentionConfig,
    RsyncSyncConfig,
    SyncEndpoint,
    SyncSlug,
    VolumeInPlaceSnapshotsConfig,
)
from nbkp.fsprotocol import LATEST_LINK, SNAPSHOTS_DIR
from nbkp.preflight import DestinationEndpointErrorKind, check_all_syncs
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests._runtimes import Capability
from tests._whole_runs import WholeRun
from tests._zfs_helpers import open_dataset
from tests.integration_fs._local_backups import T0, with_nbkp_and_the_script
from tests.integration_fs.btrfs.volume import open_btrfs_directory
from tests.integration_fs.reflink.volume import open_xfs_directory
from tests.integration_fs.zfs.volume import open_local_pool

type _OpenSource = Callable[[Path, str | None], AbstractContextManager[Path]]
"""Makes a volume and the source in it, given the directory of the test and the subdir
of the source, ``None`` for the whole volume. Returns the path of the volume."""


@contextmanager
def _in(directory: AbstractContextManager[Path], subdir: str | None) -> Generator[Path]:
    """Make a source that is an ordinary directory."""
    with directory as path:
        volume = path / "drive"
        (volume / (subdir or "")).mkdir(parents=True)
        yield volume


@contextmanager
def _btrfs(_: Path, subdir: str | None) -> Generator[Path]:
    """Make a source that is a subvolume."""
    with open_btrfs_directory() as directory:
        volume = directory / "drive"
        if subdir is not None:
            volume.mkdir()
        _create_subvolume(volume / (subdir or ""))
        yield volume


def _create_subvolume(path: Path) -> None:
    subprocess.run(["btrfs", "subvolume", "create", str(path)], check=True)


@contextmanager
def _zfs(tmp_path: Path, subdir: str | None) -> Generator[Path]:
    """Make a source that is a dataset, in the one of the volume unless it is that."""
    user = getpass.getuser()
    with (
        open_local_pool(tmp_path) as pool,
        open_dataset(pool, "drive", user=user) as volume,
        nullcontext()
        if subdir is None
        else open_dataset(pool, f"drive/{subdir}", user=user),
    ):
        yield Path(volume)


_ON_APFS = pytest.param(
    "reflink",
    lambda tmp_path, subdir: _in(nullcontext(tmp_path), subdir),
    id="reflink-apfs",
    marks=pytest.mark.skipif(sys.platform != "darwin", reason="APFS is macOS's"),
)
_ON_XFS = pytest.param(
    "reflink",
    lambda _, subdir: _in(open_xfs_directory(), subdir),
    id="reflink-xfs",
    marks=pytest.mark.needs(Capability.LOCAL_XFS),
)
_REFLINK_ON_BTRFS = pytest.param(
    "reflink",
    lambda _, subdir: _in(open_btrfs_directory(), subdir),
    id="reflink-btrfs",
    marks=pytest.mark.needs(Capability.LOCAL_BTRFS),
)
_ON_BTRFS = pytest.param(
    "btrfs",
    _btrfs,
    id="btrfs",
    marks=pytest.mark.needs(Capability.LOCAL_BTRFS),
)
_ON_ZFS = pytest.param(
    "zfs",
    _zfs,
    id="zfs",
    marks=pytest.mark.needs(Capability.LOCAL_ZFS),
)


def _config(
    engine: InPlaceSnapshotEngine,
    volume: Path,
    subdir: str | None,
    backup: Path,
    origin: Path | None = None,
) -> Config:
    """
    Return a config that copies a folder with in-place snapshots to *backup*.

    With *origin*, a sync mirrors that into the folder first.
    """
    filled = origin is not None
    config = Config(
        volumes={
            "drive": LocalVolume(
                slug="drive",
                path=str(volume),
                in_place_snapshots=VolumeInPlaceSnapshotsConfig(
                    engine=engine,
                    retention_rules=RetentionConfig(last=2),
                ),
            ),
            "backup": LocalVolume(slug="backup", path=str(backup)),
            **(
                {"origin": LocalVolume(slug="origin", path=str(origin))}
                if filled
                else {}
            ),
        },
        sync_endpoints={
            "source": SyncEndpoint(slug="source", volume="drive", subdir=subdir),
            "copy": SyncEndpoint(slug="copy", volume="backup"),
            **(
                {"origin": SyncEndpoint(slug="origin", volume="origin")}
                if filled
                else {}
            ),
        },
        syncs={
            "backup": RsyncSyncConfig(
                slug="backup",
                source="source",
                destination="copy",
            ),
            **(
                {
                    "fill": RsyncSyncConfig(
                        slug="fill",
                        source="origin",
                        destination="source",
                    ),
                }
                if filled
                else {}
            ),
        },
    ).with_in_place_snapshots()
    create_seed_sentinels(config)
    return config


@with_nbkp_and_the_script
@pytest.mark.parametrize("subdir", ["photos", None], ids=["a folder", "whole volume"])
@pytest.mark.parametrize(
    ("engine", "open_source"),
    [_ON_APFS, _ON_XFS, _REFLINK_ON_BTRFS, _ON_BTRFS, _ON_ZFS],
)
def test_each_run_backs_up_a_snapshot_and_keeps_it(
    engine: InPlaceSnapshotEngine,
    open_source: _OpenSource,
    subdir: str | None,
    run: WholeRun,
    tmp_path: Path,
) -> None:
    backup = tmp_path / "backup"
    with open_source(tmp_path, subdir) as volume:
        config = _config(engine, volume, subdir, backup)
        source = volume / (subdir or "")

        # One more run than `retention-rules` keeps, so that the last one prunes. rsync
        # skips a file of the same size and time, hence the different sizes.
        for day, content in enumerate(["one", "three", "fifteen"]):
            (source / "data").write_text(content)
            assert run(config, {}, tmp_path, T0 + timedelta(days=day)) is None

        place = volume / DEFAULT_IN_PLACE_SNAPSHOTS_DIR / (subdir or "")
        versions = sorted((place / SNAPSHOTS_DIR).iterdir())
        assert [(v / "data").read_text() for v in versions] == ["three", "fifteen"]
        assert (place / LATEST_LINK).resolve() == versions[-1].resolve()
        # The backup holds the data, and not the in-place snapshots.
        assert {p.name for p in backup.iterdir()} - {".nbkp-vol", ".nbkp-dst"} == {
            "data",
        }
        assert (backup / "data").read_text() == "fifteen"


@with_nbkp_and_the_script
@pytest.mark.parametrize("subdir", ["photos", None], ids=["a folder", "whole volume"])
@pytest.mark.parametrize(
    ("engine", "open_source"),
    [_ON_APFS, _ON_XFS, _REFLINK_ON_BTRFS, _ON_BTRFS, _ON_ZFS],
)
def test_what_a_sync_deletes_from_the_folder_stays_in_its_snapshots(
    engine: InPlaceSnapshotEngine,
    open_source: _OpenSource,
    subdir: str | None,
    run: WholeRun,
    tmp_path: Path,
) -> None:
    """The folder is a mirror that a sync fills, and that another one copies on."""
    backup, origin = tmp_path / "backup", tmp_path / "origin"
    origin.mkdir()
    with open_source(tmp_path, subdir) as volume:
        config = _config(engine, volume, subdir, backup, origin)

        (origin / "kept").touch()
        (origin / "deleted").touch()
        assert run(config, {}, tmp_path, T0) is None
        (origin / "deleted").unlink()
        assert run(config, {}, tmp_path, T0 + timedelta(days=1)) is None

        place = volume / DEFAULT_IN_PLACE_SNAPSHOTS_DIR / (subdir or "")
        first, second = sorted((place / SNAPSHOTS_DIR).iterdir())
        # Each was taken once the folder was filled, and before it was copied on.
        assert (first / "deleted").exists()
        assert (second / "kept").exists()
        assert not (second / "deleted").exists()
        assert not (volume / (subdir or "") / "deleted").exists()
        assert (backup / "kept").exists()
        assert not (backup / "deleted").exists()


@pytest.mark.needs(Capability.LOCAL_BTRFS)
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
    expected: DestinationEndpointErrorKind,
    *,
    nested: bool,
) -> None:
    with open_btrfs_directory() as directory:
        volume = directory / "drive"
        volume.mkdir()
        if nested:
            _create_subvolume(volume / "photos")
            _create_subvolume(volume / "photos/phone")
        else:
            (volume / "photos").mkdir()
        config = _config("btrfs", volume, "photos", tmp_path / "backup")

        result = check_all_syncs(config, resolved_endpoints={}, platform=sys.platform)

        status = result.sync_statuses[SyncSlug("snapshot-source")]
        assert status.destination_endpoint_status is not None
        assert expected in status.destination_endpoint_status.errors
