"""Render what ``nbkp init`` found and did, as text and JSON."""

import posixpath

from rich.text import Text

from nbkp.credentials.output import credential_error_message
from nbkp.fsprotocol import DESTINATION_SENTINEL
from nbkp.identity.folders import FolderInit, FolderInitKind
from nbkp.identity.init_handler import InitRequest, InitResult
from nbkp.identity.init_volumes import WAITING, LeftOut, PlaceInit, VolumeInit
from nbkp.identity.look import AWAY, StepResult, VolumeLookKind
from nbkp.identity.output.places import (
    line,
    look_refusal,
    place_label,
    place_problem,
    titled,
)
from nbkp.identity.script import StepKind, StepOutcome
from nbkp.lockfile import LOCK_FILE
from nbkp.policy import Severity
from nbkp.syncengine.rclone.output import sharing_reason


def format_volume_init(result: VolumeInit, name: str) -> Text:
    """Return the lines for one volume: its *name*, then each thing it needs."""
    if result.kind is not VolumeLookKind.READY:
        severity = Severity.WARNING if result.kind in AWAY else Severity.ERROR
        return titled(name, [line(severity, look_refusal(result.kind, result))])
    lines = [line for place in result.places for line in _place_lines(place, result)]
    stopped = "nothing is written to this volume until that is corrected"
    return titled(
        f"{name} ({result.path})",
        [
            *(lines or [line(Severity.OK, "has its id, and all that its syncs need")]),
            *([line(Severity.ERROR, stopped)] if result.is_stopped else []),
        ],
    )


def _place_lines(place: PlaceInit, result: VolumeInit) -> list[Text]:
    """Return the lines for what is to be known of *place*, none when all is well."""
    what = place_label(place.name, place.path, is_volume=place.is_volume)
    problem = _problem(place, what, result)
    if problem:
        wrong = [s for s in place.steps if _severity(s.outcome) is Severity.ERROR]
        return [
            line(_problem_severity(place), problem),
            *(line(Severity.ERROR, _step(s)) for s in wrong),
        ]
    left = [s for s in place.steps if s.outcome is not StepOutcome.THERE]
    has_files = f"{what} has files: {_some_names(place.names)}"
    return [
        *([line(Severity.WARNING, has_files)] if place.names else []),
        *(line(_severity(s.outcome), _step(s)) for s in left),
    ]


def _problem_severity(place: PlaceInit) -> Severity:
    waits = place.left_out in WAITING
    return Severity.WARNING if waits else Severity.ERROR


def _problem(place: PlaceInit, what: str, result: VolumeInit) -> str:
    """Return why nothing is done about *place*, empty when something is."""
    by_volume = f"add --volume {result.volume_slug}"
    match place.left_out:
        case LeftOut.UNIDENTIFIED:
            return (
                f"{what} has no id, and the config does not say which drive it is on."
                f" If it is the right one, {by_volume}"
            )
        case LeftOut.LOST_ID:
            return (
                f"{what} has an id in {LOCK_FILE}, and none there: it is another drive"
                f" or folder, or its sentinel was deleted. If it is the right one,"
                f" {by_volume}"
            )
        case LeftOut.NOT_UNDERSTOOD:
            return (
                f"{what} has a sentinel that nbkp does not understand: somebody"
                " changed it, or a newer nbkp wrote it. If it is the right one,"
                f" {by_volume}"
            )
        case LeftOut.HAS_FILES:
            return (
                f"{what} has files, and its sync deletes those that its source does"
                f" not have: {_some_names(place.names)}. If it is the right folder,"
                " name its sync with --sync, or add --allow-existing-files"
            )
        case None:
            return place_problem(place.found, what, _full_path(place, result))


def _full_path(place: PlaceInit, result: VolumeInit) -> str:
    return posixpath.normpath(posixpath.join(result.path or "", place.path))


def volume_init_json(result: VolumeInit) -> dict[str, object]:
    """Return the ``-o json`` entry of one volume."""
    return {
        "volume": result.volume_slug,
        "status": result.kind,
        "path": result.path,
        "detail": result.detail,
        "places": [_place_json(place) for place in result.places],
    }


def _place_json(place: PlaceInit) -> dict[str, object]:
    return {
        "kind": "volume" if place.is_volume else "sync-endpoint",
        "name": place.name,
        "path": place.path,
        "status": place.found.status,
        "id": str(place.place_id) if place.place_id is not None else None,
        "other_name": place.found.other_name,
        "left_out": place.left_out,
        "names": list(place.names),
        "steps": [
            {
                "kind": r.step.kind,
                "path": r.step.path,
                "outcome": r.outcome,
                "error": r.error or None,
            }
            for r in place.steps
        ],
    }


def folder_init_severity(result: FolderInit) -> Severity:
    """Return how bad what *result* says is."""
    match result.kind:
        case FolderInitKind.THERE | FolderInitKind.NOT_MARKED | FolderInitKind.MARKED:
            return Severity.OK
        case (
            FolderInitKind.NO_ANSWER
            | FolderInitKind.HAS_FILES
            | FolderInitKind.CAN_BE_SHARED
        ):
            return Severity.WARNING
        case _:
            return Severity.ERROR


def folder_init_message(result: FolderInit) -> str:
    """Return the sentence for the folder of one sync, which it starts with."""
    return f"{result.sync_slug}: {_folder(result)}"


def _folder(result: FolderInit) -> str:
    folder, name_it = result.folder, f"--sync {result.sync_slug}"
    match result.kind:
        case FolderInitKind.THERE:
            return f"{folder} is marked already"
        case FolderInitKind.NOT_MARKED:
            return f"would mark {folder}{_with_whom(result)}{_contents(result)}"
        case FolderInitKind.MARKED:
            return f"marked {folder}{_with_whom(result)}{_contents(result)}"
        case FolderInitKind.HAS_FILES:
            return (
                f"{folder} has files, and nothing says that they belong to this sync:"
                f" {_some_names(result.names)}. If it is the right folder, add"
                f" {name_it}, or --allow-existing-files with --all"
            )
        case FolderInitKind.HIDES_NAMES:
            return (
                f"{folder} has names that rclone cannot decrypt, as when the password"
                " of the remote is not the one they were encrypted with. If it is, add"
                f" {name_it}"
            )
        case FolderInitKind.OF_ANOTHER_SYNC:
            return (
                f"{folder} belongs to {result.detail}, and {_why_not(result)}. Correct"
                f" the path of this one. {_if_it_left(result)}"
            )
        case FolderInitKind.CAN_BE_SHARED:
            return (
                f"{folder} belongs to {result.detail}, and this sync can share it."
                f" If it is the right folder, add {name_it}"
            )
        case FolderInitKind.SHARED_UNSAFELY:
            return (
                f"{folder} also belongs to {result.detail}, and {_why_not(result)}."
                f" Correct the filters. {_if_it_left(result)}"
            )
        case FolderInitKind.UNREADABLE:
            return (
                f"{folder} has a {DESTINATION_SENTINEL} that nbkp does not understand."
                f" If the folder is the right one, add {name_it}"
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


def _if_it_left(result: FolderInit) -> str:
    return (
        f"If {result.detail} no longer writes there, delete {DESTINATION_SENTINEL} in"
        f" the folder, or remove {result.detail} from the config, then add"
        f" --sync {result.sync_slug}"
    )


def _contents(result: FolderInit) -> str:
    """Return what a person should know of a folder that they name."""
    if result.hides_names:
        return ", which has names that rclone cannot decrypt: check the password"
    if result.names and not (result.shared_with or result.unshareable):
        return f", which has files: {_some_names(result.names)}"
    return ""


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


def init_json(result: InitResult, request: InitRequest) -> dict[str, object]:
    """Return the ``-o json`` output of the whole command."""
    return {
        **({} if request.writes else {"dry_run": True}),
        "volumes": [volume_init_json(volume) for volume in result.volumes],
        "folders": [folder_init_json(folder) for folder in result.folders],
    }


def init_end(result: InitResult, request: InitRequest) -> str:
    """Return what there is to say once all the volumes and folders are shown."""
    if not result.volumes:
        return "The config has no volumes."
    if not result.has_changes:
        return (
            "Nothing is missing. The next run records what is new in nbkp.lock."
            if result.is_done() and not result.skips_some
            else "See above what is left."
        )
    if request.writes:
        if not result.wrote:
            return "Nothing was written: see above what is left."
        left = "" if result.is_done() else " See above what is left."
        return (
            "See what the next run would do with nbkp run --dry-run. It records the ids"
            f" in nbkp.lock, and then only uses these drives and folders.{left}"
        )
    if request.dry_run:
        return "Nothing was changed. To do it, leave out --dry-run."
    return (
        "Nothing was changed. Check that each of these is the right drive or folder: a"
        " sync deletes what its source does not have. Then give them their ids with"
        " nbkp init --all, or only some of them with --volume or --sync."
    )


def _severity(outcome: StepOutcome) -> Severity:
    match outcome:
        case (
            StepOutcome.THERE
            | StepOutcome.CREATED
            | StepOutcome.MISSING
            | StepOutcome.STALE
            | StepOutcome.UPDATED
        ):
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
        case StepOutcome.STALE:
            return f"would update {path} ({what})"
        case StepOutcome.UPDATED:
            return f"updated {path} ({what})"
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
            return f"{path} could not be made or read: {result.error}"
