"""What each snapshot engine says about itself."""

from dataclasses import dataclass

from nbkp.snapshotengine.common import CreateSnapshotFn, DeleteSnapshotFn


@dataclass(frozen=True, kw_only=True)
class EngineDescription:
    """
    What the callers need to know of a snapshot engine.

    No field has a default, so that the type checker asks a new engine for each.
    """

    create_snapshot: CreateSnapshotFn | None
    """How it snapshots ``staging/``. ``None`` when it has none, and the sync writes
    into the new snapshot directly."""
    delete_snapshot: DeleteSnapshotFn
    """How it deletes a snapshot."""
    programs: tuple[str, ...]
    """The programs that its steps run on the destination's host."""
    script_summary: str
    """What a generated script does with it, for the script's header."""
