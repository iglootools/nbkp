"""What the callers ask of a snapshot engine, whichever engine it is."""

from typing import assert_never

from nbkp.config import SnapshotMode
from nbkp.snapshotengine import directories
from nbkp.snapshotengine.btrfs import engine as btrfs
from nbkp.snapshotengine.common import CreateSnapshotFn, DeleteSnapshotFn
from nbkp.snapshotengine.reflink import engine as reflink
from nbkp.snapshotengine.zfs import engine as zfs


def creation_of(mode: SnapshotMode) -> CreateSnapshotFn | None:
    """
    Return how the engine of *mode* snapshots ``staging/``.

    ``None`` when the mode has no ``staging/``: without snapshots, or with hard-link
    ones, which the sync writes into directly.
    """
    match mode:
        case "btrfs":
            return btrfs.create_snapshot
        case "reflink":
            return reflink.create_snapshot
        case "zfs":
            return zfs.create_snapshot
        case "hard-link" | "none":
            return None
        case _:
            assert_never(mode)


def deletion_of(mode: SnapshotMode) -> DeleteSnapshotFn | None:
    """Return how the engine of *mode* deletes a snapshot; ``None`` without one."""
    match mode:
        case "btrfs":
            return btrfs.delete_snapshot
        case "hard-link" | "reflink":
            return directories.delete_snapshot
        case "zfs":
            return zfs.delete_snapshot
        case "none":
            return None
        case _:
            assert_never(mode)
