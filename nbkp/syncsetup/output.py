"""Render what ``syncs init`` found and did, as text and JSON."""

from rich.text import Text

from nbkp.policy import Severity
from nbkp.syncsetup.init import AWAY, StepResult, VolumeInit, VolumeInitKind
from nbkp.syncsetup.script import StepKind, StepOutcome
from nbkp.theme import severity_style, severity_symbol


def format_volume_init(result: VolumeInit, name: str) -> Text:
    """Return the lines for one volume: its *name*, then each thing it needs."""
    if result.kind is not VolumeInitKind.READY:
        severity = Severity.WARNING if result.kind in AWAY else Severity.ERROR
        return _lines(name, [_line(severity, _refusal(result))])
    left = [r for r in result.steps if r.outcome is not StepOutcome.THERE]
    return _lines(
        f"{name} ({result.path})",
        [_line(_severity(r.outcome), _step(r)) for r in left]
        or [_line(Severity.OK, "has all that its syncs need")],
    )


def volume_init_json(result: VolumeInit) -> dict[str, object]:
    """Return the ``-o json`` entry of one volume."""
    return {
        "volume": result.volume_slug,
        "status": result.kind,
        "path": result.path,
        "detail": result.detail,
        "steps": [
            {
                "kind": r.step.kind,
                "path": r.step.path,
                "outcome": r.outcome,
                "error": r.error or None,
            }
            for r in result.steps
        ],
    }


def _lines(title: str, lines: list[Text]) -> Text:
    return Text("\n").join([Text(title, "bold"), *lines])


def _line(severity: Severity, text: str) -> Text:
    symbol = (severity_symbol(severity), severity_style(severity))
    return Text.assemble("  ", symbol, f" {text}")


def _severity(outcome: StepOutcome) -> Severity:
    match outcome:
        case StepOutcome.THERE | StepOutcome.CREATED | StepOutcome.MISSING:
            return Severity.OK
        case (
            StepOutcome.NO_FOLDER
            | StepOutcome.EMPTY
            | StepOutcome.HAS_SNAPSHOTS
            | StepOutcome.NEEDS_ROOT
            | StepOutcome.FAILED
        ):
            return Severity.ERROR


_WHAT = {
    StepKind.VOLUME_MARKER: "marks the volume",
    StepKind.FOLDER: "folder",
    StepKind.SOURCE_MARKER: "marks a source",
    StepKind.DESTINATION_MARKER: "marks a destination",
    StepKind.STAGING: "where syncs write",
    StepKind.SNAPSHOTS: "holds the snapshots",
    StepKind.LATEST: "the latest snapshot, none yet",
}


def _step(result: StepResult) -> str:
    path, what = result.step.path, _WHAT[result.step.kind]
    folder = path.rpartition("/")[0] or "the volume"
    match result.outcome:
        case StepOutcome.THERE:
            return f"{path}: already there"
        case StepOutcome.MISSING:
            return f"would create {path} ({what})"
        case StepOutcome.CREATED:
            return f"created {path} ({what})"
        case StepOutcome.NO_FOLDER:
            return (
                f"{folder} does not exist, and is to be backed up: correct the subdir,"
                " or create it with what it is to hold"
            )
        case StepOutcome.EMPTY:
            return (
                f"{folder} is empty, and is to be backed up: put something in it first,"
                " as its sync could otherwise empty the backup"
            )
        case StepOutcome.HAS_SNAPSHOTS:
            return (
                f"{path} is missing, but there are snapshots: `nbkp preflight"
                " troubleshoot` shows how to point it at the newest one"
            )
        case StepOutcome.NEEDS_ROOT:
            return f"{path} has to be a ZFS dataset, which only root can create"
        case StepOutcome.FAILED:
            return f"{path} could not be created: {result.error}"


def _refusal(result: VolumeInit) -> str:
    path = result.path
    match result.kind:
        case VolumeInitKind.READY:
            return ""
        case VolumeInitKind.NOT_MOUNTED:
            return "skipped: it is not mounted"
        case VolumeInitKind.UNREACHABLE:
            return f"skipped: its host is out of reach ({result.detail})"
        case VolumeInitKind.WRONG_DRIVE:
            return (
                "its drive is not what the config says: see"
                f" nbkp disks check -v {result.volume_slug}"
            )
        case VolumeInitKind.NO_FOLDER:
            return f"{path} is not a folder that nbkp can open"
        case VolumeInitKind.ON_SYSTEM_DISK:
            return (
                f"{path} is on the disk of the system. If a drive belongs there, mount"
                " it first. If that is where the volume is meant to be, add"
                f" --allow-system-disk {result.volume_slug}"
            )
        case VolumeInitKind.MOVED:
            return f"another disk is now at {path}: nothing was written. Try again"
        case VolumeInitKind.FAILED:
            return f"could not look at it: {result.detail or 'unknown error'}"
