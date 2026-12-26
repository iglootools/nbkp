"""Integration tests: what every snapshot engine must do, on a local volume."""

import getpass
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import assert_never

import pytest

from nbkp.config.protocol import SnapshotEngine
from tests._runtimes import Capability
from tests._whole_runs import ENGINES, WholeRun
from tests._zfs_helpers import open_destination
from tests.integration_fs._local_backups import (
    check_each_run_keeps_its_own_version,
    with_nbkp_and_the_script,
)
from tests.integration_fs.btrfs.volume import open_btrfs_directory
from tests.integration_fs.reflink.volume import open_xfs_directory
from tests.integration_fs.zfs.volume import open_local_pool


@dataclass(frozen=True)
class _Volume:
    """A filesystem that an engine supports."""

    needs: tuple[Capability, ...]
    open_directory: Callable[[Path], AbstractContextManager[Path]]
    """Creates a destination there, given the directory of the test."""


def _volume_for(engine: SnapshotEngine) -> _Volume:
    """Return where to test *engine*. The type check fails when one is missing."""
    match engine:
        case "hard-link":
            return _Volume((), lambda tmp_path: nullcontext(tmp_path / "dst"))
        case "btrfs":
            return _Volume((Capability.LOCAL_BTRFS,), lambda _: open_btrfs_directory())
        case "reflink":
            return _Volume((Capability.LOCAL_XFS,), lambda _: open_xfs_directory())
        case "zfs":
            return _Volume((Capability.LOCAL_ZFS,), _open_zfs_directory)
        case _:
            assert_never(engine)


@contextmanager
def _open_zfs_directory(tmp_path: Path) -> Generator[Path]:
    with (
        open_local_pool(tmp_path) as pool,
        open_destination(pool, "photos", user=getpass.getuser()) as destination,
    ):
        yield Path(destination.path)


@with_nbkp_and_the_script
@pytest.mark.parametrize(
    "engine",
    [
        pytest.param(engine, marks=pytest.mark.needs(*_volume_for(engine).needs))
        for engine in ENGINES
    ],
)
def test_each_run_keeps_its_own_version(
    engine: SnapshotEngine,
    run: WholeRun,
    tmp_path: Path,
) -> None:
    with _volume_for(engine).open_directory(tmp_path) as destination:
        check_each_run_keeps_its_own_version(run, engine, tmp_path, destination)
