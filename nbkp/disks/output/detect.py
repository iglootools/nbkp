"""Render what ``disks detect`` found, as text and JSON."""

from dataclasses import asdict

from rich.text import Text

from nbkp.disks.detect import Detection, DetectionKind
from nbkp.disks.output.check import describe_contents, describe_problem
from nbkp.policy import Severity
from nbkp.theme import severity_style, severity_symbol


def format_detection(detection: Detection, name: str) -> Text:
    """Return the lines for one volume: its *name*, then its UUID or why it has none."""
    found = detection.kind is DetectionKind.FOUND
    severity = Severity.OK if found else Severity.ERROR
    return Text.assemble(
        (name, "bold"),
        "\n  ",
        (severity_symbol(severity), severity_style(severity)),
        f" {_detail(detection)}",
    )


def detection_json(detection: Detection) -> dict[str, object]:
    """Return the ``-o json`` entry of one volume."""
    return {
        "volume": detection.volume_slug,
        "status": detection.kind,
        "key": detection.key,
        "uuid": detection.uuid,
        "devices": [asdict(device) for device in detection.devices],
        "contents": [asdict(device) for device in detection.contents],
        "problem": asdict(detection.problem) if detection.problem is not None else None,
    }


def _detail(detection: Detection) -> str:
    match detection.kind:
        case DetectionKind.FOUND:
            [device] = detection.devices
            return f"{detection.key}: {detection.uuid} ({device.path})"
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
