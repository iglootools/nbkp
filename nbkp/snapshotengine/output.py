"""Render snapshot operations: their names, and the retention a sync keeps."""

from nbkp.config import RetentionConfig
from nbkp.config.output import format_retention
from nbkp.snapshotengine.errors import SnapshotOp


def retention_display(retention_rules: RetentionConfig | None) -> str:
    """Return the retention column: ``unlimited``, or ``keep 10 last, 4 weekly``."""
    if retention_rules is None:
        return "unlimited"
    else:
        return format_retention(retention_rules)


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
