"""What the callers ask of a snapshot engine, whichever engine it is."""

from nbkp.config import SnapshotMode
from nbkp.snapshotengine import directories
from nbkp.snapshotengine.btrfs import engine as btrfs
from nbkp.snapshotengine.common import DeleteSnapshotFn


def deletion_of(mode: SnapshotMode) -> DeleteSnapshotFn | None:
    """Return how the engine of *mode* deletes a snapshot; ``None`` without one."""
    match mode:
        case "btrfs":
            return btrfs.delete_snapshot
        case "hard-link":
            return directories.delete_snapshot
        case "none":
            return None
