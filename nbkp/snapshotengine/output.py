"""Render snapshot operations: their names, and the retention a sync keeps."""

from nbkp.snapshotengine.errors import SnapshotOp


def retention_display(max_snapshots: int | None) -> str:
    """Return the retention column text: ``unlimited`` or ``keep N``."""
    if max_snapshots is None:
        return "unlimited"
    else:
        return f"keep {max_snapshots}"


_OPERATIONS: dict[SnapshotOp, str] = {
    SnapshotOp.CREATE: "create snapshot",
    SnapshotOp.MKDIR: "create snapshot directory",
    SnapshotOp.MAKE_WRITABLE: "make snapshot writable",
    SnapshotOp.MAKE_READONLY: "make snapshot read-only",
    SnapshotOp.DELETE: "delete snapshot",
    SnapshotOp.LIST: "list snapshots",
    SnapshotOp.READ_LATEST: "read latest symlink",
    SnapshotOp.UPDATE_LATEST: "update latest symlink",
}


def format_operation(op: SnapshotOp) -> str:
    """Return the human phrase for a snapshot operation, e.g. ``delete snapshot``."""
    return _OPERATIONS[op]
