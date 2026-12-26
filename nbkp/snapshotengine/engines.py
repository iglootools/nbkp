"""What the callers ask of a snapshot engine, whichever engine it is."""

from typing import assert_never

from nbkp.config import SnapshotEngine, SnapshotMode
from nbkp.snapshotengine.btrfs import engine as btrfs
from nbkp.snapshotengine.description import EngineDescription
from nbkp.snapshotengine.hardlink import engine as hardlink
from nbkp.snapshotengine.reflink import engine as reflink
from nbkp.snapshotengine.zfs import engine as zfs


def engine_of(mode: SnapshotMode) -> EngineDescription | None:
    """Return the engine of *mode*; ``None`` without snapshots."""
    return None if mode == "none" else describe(mode)


def describe(engine: SnapshotEngine) -> EngineDescription:
    """Return what *engine* says about itself."""
    match engine:
        case "btrfs":
            return btrfs.DESCRIPTION
        case "hard-link":
            return hardlink.DESCRIPTION
        case "reflink":
            return reflink.DESCRIPTION
        case "zfs":
            return zfs.DESCRIPTION
        case _:
            assert_never(engine)
