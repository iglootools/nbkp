"""Render what compacting disk images did, as text and JSON."""

from collections.abc import Sequence

from rich.text import Text

from nbkp.disks.compacting import VolumeCompaction
from nbkp.disks.output.lifecycle import (
    compact_failure_detail,
    compact_result_json,
    reclaimed_detail,
)
from nbkp.policy import Severity
from nbkp.theme import dry_run_labeled, severity_style, severity_symbol


def compaction_severity(compaction: VolumeCompaction) -> Severity:
    """Return how bad it is: whoever asked for it wants every image compacted."""
    return Severity.OK if compaction.result.success else Severity.ERROR


def compaction_detail(compaction: VolumeCompaction) -> str | None:
    """Return how much was freed, or why the image was not compacted."""
    result = compaction.result
    return (
        reclaimed_detail(result) or "nothing to free"
        if result.success
        else compact_failure_detail(result)
    )


def format_planned_compaction(compaction: VolumeCompaction) -> Text:
    """Return the labeled dry-run line of an image."""
    severity = compaction_severity(compaction)
    detail = compact_failure_detail(compaction.result)
    verb = "Would compact" if compaction.result.success else "Cannot compact"
    return dry_run_labeled(
        Text.assemble(
            (severity_symbol(severity), severity_style(severity)),
            f" {verb} {compaction.volume_slug}",
            *([(f" ({detail})", "dim")] if detail is not None else []),
        ),
    )


def compactions_json(
    compactions: Sequence[VolumeCompaction],
) -> list[dict[str, object]]:
    """Return one ``-o json`` entry per image, named by its volume."""
    return [
        {"volume": c.volume_slug, **compact_result_json(c.result)} for c in compactions
    ]
