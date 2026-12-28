"""Render what ``disks detect`` found, as text and JSON."""

from dataclasses import asdict
from pathlib import Path

from rich.text import Text

from nbkp.disks.detect import Detection, DetectionKind
from nbkp.disks.output.check import describe_contents, describe_problem
from nbkp.policy import Severity
from nbkp.theme import severity_style, severity_symbol


def format_detection(detection: Detection, name: str) -> Text:
    """Return the lines for one volume: its *name*, then its UUID or why it has none."""
    ok, error = Severity.OK, Severity.ERROR
    if detection.lacks_uuid:
        lines = [(severity_symbol(error), severity_style(error), _detail(detection))]
    else:
        found = [
            *([_detail(detection)] if detection.kind is DetectionKind.FOUND else []),
            *(f"{key}: {value}" for key, value in detection.described.items()),
        ]
        notes = _notes(detection)
        lines = [
            *((severity_symbol(ok), severity_style(ok), line) for line in found),
            *(("—", "dim", note) for note in notes),
        ]
    return Text.assemble(
        (name, "bold"),
        *(
            part
            for symbol, style, line in lines
            for part in ("\n  ", (symbol, style), f" {line}")
        ),
    )


def _notes(detection: Detection) -> list[str]:
    """Return why there is not more to add to the config."""
    if detection.kind is DetectionKind.AWAY:
        return [_detail(detection)]
    if detection.is_locked:
        locked = "its filesystem does not show, as it is locked"
        return [f"{locked}. `nbkp disks mount` unlocks it"]
    if not detection.is_news:
        return ["the drive says nothing more than its config"]
    return []


def format_update(detection: Detection, path: Path) -> Text:
    """Return the line that says what was added to the config, and to which file."""
    keys = ", ".join(detection.added_keys)
    return Text(f"Updated {detection.volume_slug} in {path}: {keys}")


def detection_json(
    detection: Detection,
    path: Path,
    *,
    written: bool,
) -> dict[str, object]:
    """Return the ``-o json`` entry of one volume, which the file at *path* defines."""
    return {
        "volume": detection.volume_slug,
        "file": str(path),
        "written": written,
        "status": detection.kind,
        "key": detection.key,
        "uuid": detection.uuid,
        "drive": detection.described,
        "is_locked": detection.is_locked,
        "devices": [asdict(device) for device in detection.devices],
        "contents": [asdict(device) for device in detection.contents],
        "problem": asdict(detection.problem) if detection.problem is not None else None,
    }


def _detail(detection: Detection) -> str:
    match detection.kind:
        case DetectionKind.FOUND:
            [device] = detection.devices
            return f"{detection.key}: {detection.uuid} ({device.path})"
        case DetectionKind.KNOWN:
            return ""
        case DetectionKind.AWAY:
            return (
                describe_problem(detection.problem)
                if detection.problem is not None
                else "it is not attached, so it could not be read"
            )
        case DetectionKind.SEVERAL:
            return (
                f"several fit: {describe_contents(detection.devices)}. Say more of it"
                " under `drive`, such as its disk"
            )
        case DetectionKind.NO_UUID:
            return (
                f"it is {describe_contents(detection.devices)}, which has no UUID that"
                " the config can name it by"
            )
        case DetectionKind.NOTHING_FITS:
            return (
                f"its disk holds {describe_contents(detection.contents)}, and nothing"
                " that fits its config. If the drive is new, create it with"
                " `nbkp disks create-script`"
            )
        case DetectionKind.NOT_ATTACHED:
            return "no drive that is attached has the disk or the labels of its config"
        case DetectionKind.NOT_READ:
            return (
                describe_problem(detection.problem)
                if detection.problem is not None
                else "it could not be read"
            )
