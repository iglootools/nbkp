"""Render what ``syncs init`` found and did, as text and JSON."""

from rich.text import Text

from nbkp.credentials.output import credential_error_message
from nbkp.fsprotocol import DESTINATION_SENTINEL
from nbkp.policy import Severity
from nbkp.syncengine.rclone.output import sharing_reason
from nbkp.syncsetup.folders import FolderInit, FolderInitKind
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


def folder_init_severity(result: FolderInit) -> Severity:
    """Return how bad what *result* says is."""
    match result.kind:
        case FolderInitKind.THERE | FolderInitKind.NOT_MARKED | FolderInitKind.MARKED:
            return Severity.OK
        case FolderInitKind.NO_ANSWER:
            return Severity.WARNING
        case _:
            return Severity.ERROR


def folder_init_message(result: FolderInit) -> str:
    """Return the sentence for the folder of one sync, which it starts with."""
    return f"{result.sync_slug}: {_folder(result)}"


def _folder(result: FolderInit) -> str:
    folder, adopt = result.folder, f"--adopt {result.sync_slug}"
    match result.kind:
        case FolderInitKind.THERE:
            return f"{folder} is marked already"
        case FolderInitKind.NOT_MARKED:
            return f"would mark {folder}{_with_whom(result)}"
        case FolderInitKind.MARKED:
            return f"marked {folder}{_with_whom(result)}"
        case FolderInitKind.HAS_FILES:
            return (
                f"{folder} has files, and nothing says that they belong to this sync:"
                f" {_some_names(result.names)}"
            )
        case FolderInitKind.HIDES_NAMES:
            return (
                f"{folder} has names that rclone cannot decrypt, as when the password"
                " of the remote is not the one they were encrypted with. If it is, add"
                f" {adopt}"
            )
        case FolderInitKind.OF_ANOTHER_SYNC:
            return (
                f"{folder} belongs to {result.detail}, and {_why_not(result)}. Correct"
                f" the path of this one. If it replaces {result.detail}, add {adopt}"
            )
        case FolderInitKind.CAN_BE_SHARED:
            return (
                f"{folder} belongs to {result.detail}, and this sync can share it."
                f" If it is the right folder, add {adopt}"
            )
        case FolderInitKind.SHARED_UNSAFELY:
            return (
                f"{folder} also belongs to {result.detail}, and {_why_not(result)}."
                f" Correct the filters, or take it from {result.detail} with {adopt}"
            )
        case FolderInitKind.UNREADABLE:
            return (
                f"{folder} has a {DESTINATION_SENTINEL} that nbkp does not understand."
                f" If the folder is the right one, add {adopt}"
            )
        case FolderInitKind.NO_ANSWER:
            return "skipped: its service, or the host that runs it, does not answer"
        case FolderInitKind.NO_CREDENTIAL:
            return f"could not look at {folder}: {_detail(result)}"
        case FolderInitKind.REFUSED:
            return (
                f"{folder} could not be looked at or marked:"
                f" {result.detail or 'no reason was given'}. `nbkp preflight"
                " troubleshoot` shows how to fix it"
            )


def _why_not(result: FolderInit) -> str:
    return "; ".join(sharing_reason(why, sync) for sync, why in result.unshareable)


def _with_whom(result: FolderInit) -> str:
    shared = ", ".join(result.shared_with)
    lost = ", ".join(sync for sync, _ in result.unshareable)
    return (
        f"{f', shared with {shared}' if shared else ''}"
        f"{f', taken from {lost}, which stops ({_why_not(result)})' if lost else ''}"
    )


def _detail(result: FolderInit) -> str:
    error = result.credential_error
    return credential_error_message(error) if error is not None else result.detail


_NAMES_SHOWN = 5


def _some_names(names: tuple[str, ...]) -> str:
    more = len(names) - _NAMES_SHOWN
    shown = ", ".join(names[:_NAMES_SHOWN])
    return f"{shown}{f' and {more} more' if more > 0 else ''}"


def folder_init_json(result: FolderInit) -> dict[str, object]:
    """Return the ``-o json`` entry of the folder of one sync."""
    return {
        "sync": result.sync_slug,
        "folder": result.folder,
        "status": result.kind,
        "detail": _detail(result) or None,
        "names": list(result.names),
        "shared_with": list(result.shared_with),
        "cannot_share": [
            {
                "sync": sync,
                "why": why.kind,
                "detail": why.detail or None,
                "same_as": why.same_as or None,
            }
            for sync, why in result.unshareable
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
