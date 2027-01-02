"""Render what ``nbkp lock`` found and recorded, as text and JSON."""

import posixpath
from collections.abc import Iterable, Mapping

from rich.text import Text

from nbkp.config import VolumeSlug
from nbkp.credentials.output import credential_error_message
from nbkp.identity.lock_handler import FolderAnswer, LockRequest, LockResult
from nbkp.identity.lock_update import (
    ChangeKind,
    Leftovers,
    LockChange,
    PlaceConflict,
    SourceConflict,
)
from nbkp.identity.look import AWAY, VolumeLook, VolumeLookKind
from nbkp.identity.output.cloud import folder_conflicts
from nbkp.identity.output.places import (
    line,
    look_refusal,
    place_label,
    place_problem,
    titled,
)
from nbkp.identity.places import PlaceStatus
from nbkp.lockfile import LOCK_FILE
from nbkp.policy import Severity


def format_lock_result(
    result: LockResult,
    request: LockRequest,
    names: Mapping[VolumeSlug, str],
) -> Text:
    """Return the lines for each volume, as *names* calls it, then the end."""
    volumes = [
        _volume_lines(look, result, names.get(look.volume_slug, look.volume_slug))
        for look in result.looks
    ]
    cloud = [_folder_line(folder, result) for folder in result.folders]
    sources = [
        *(line(Severity.OK, _change(c)) for c in result.update.changes if c.sources),
        *(line(Severity.ERROR, source_conflict(c)) for c in result.update.sources),
    ]
    lost = [
        *(
            line(Severity.WARNING, f"{name}: no longer recorded, as it is away")
            for name in result.forgotten.gone
        ),
        *(
            line(Severity.WARNING, f"{name}: not what it was, by its id or its sources")
            for name in result.forgotten.changed
        ),
    ]
    return Text("\n").join(
        [
            *volumes,
            *([titled("Cloud folders", cloud)] if cloud else []),
            *([titled("Destinations", sources)] if sources else []),
            *([titled("Next to the former lock", lost)] if lost else []),
            Text(f"\n{_end(result, request)}"),
        ],
    )


def _folder_line(folder: FolderAnswer, result: LockResult) -> Text:
    look, slug = folder.look, folder.sync_slug
    if look is None:
        severity = Severity.ERROR if folder.is_refused else Severity.WARNING
        return line(severity, f"{slug}: {_unanswered(folder)}")
    conflicts = [c for c in result.update.folders if c.sync_slug == slug]
    if conflicts:
        return line(Severity.ERROR, "; ".join(folder_conflicts(conflicts)))
    changes = [c for c in result.update.changes if c.name == look.folder]
    said = [_change(change) for change in changes if not change.sources]
    return line(
        Severity.OK,
        f"{slug}: {said[0] if said else f'{look.folder}, as the lock has it'}",
    )


def _unanswered(folder: FolderAnswer) -> str:
    if folder.credential_error is not None:
        return credential_error_message(folder.credential_error)
    elif folder.is_refused:
        said = folder.answer.detail or "no reason was given"
        return (
            f"its cloud folder could not be looked at: {said}. `nbkp preflight"
            " troubleshoot` shows how to fix it"
        )
    else:
        return "skipped: its service, or the host that runs it, does not answer"


def _volume_lines(look: VolumeLook, result: LockResult, name: str) -> Text:
    if look.kind is not VolumeLookKind.READY:
        severity = Severity.WARNING if look.kind in AWAY else Severity.ERROR
        return titled(name, [line(severity, look_refusal(look.kind, look))])
    here = {place.name for place in look.places}
    lines = [
        *(
            line(Severity.OK, _change(change))
            for change in result.update.changes
            if change.name in here and not change.sources
        ),
        *(
            line(Severity.ERROR, place_conflict(conflict))
            for conflict in result.update.places
            if conflict.volume_slug == look.volume_slug
        ),
    ]
    return titled(
        f"{name} ({look.path})",
        lines or [line(Severity.OK, "as the lock has it")],
    )


def _change(change: LockChange) -> str:
    what = "this volume" if change.is_volume else str(change.name)
    match change.kind:
        case ChangeKind.ADDED:
            return f"{what}: new"
        case ChangeKind.ACCEPTED:
            return f"{what}: another one than before, accepted"
        case ChangeKind.SOURCES_ADDED:
            return f"{what}: a copy of {', '.join(change.sources)}"
        case ChangeKind.SOURCES_ACCEPTED:
            return f"{what}: now a copy of {', '.join(change.sources)}, accepted"


def place_conflict(conflict: PlaceConflict) -> str:
    """Return why a place is not recorded, and what to do."""
    look, slug = conflict.look, conflict.volume_slug
    what = place_label(look.name, look.path, is_volume=look.is_volume)
    match look.found.status:
        case PlaceStatus.WITHOUT_ID:
            return f"{what} has no id yet: see nbkp init"
        case PlaceStatus.LOST_ID:
            return (
                f"{what} has an id in the lock, and none there: it is another drive or"
                " folder, or its sentinel was deleted. If it is the right one, give it"
                f" an id with nbkp init --volume {slug}"
            )
        case PlaceStatus.NOT_UNDERSTOOD:
            return (
                f"{what} has a sentinel that nbkp does not understand: see nbkp init"
                f" --volume {slug}"
            )
        case _:
            path = posixpath.join(conflict.volume_path or "", look.path)
            return place_problem(look.found, what, posixpath.normpath(path))


def source_conflict(conflict: SourceConflict) -> str:
    """Return why a destination may not get another source, and what to do."""
    sync = conflict.syncs[-1]
    return (
        f"{conflict.destination} is a copy of {', '.join(conflict.locked)}, and"
        f" {sync} would now make it the copy of something else. Correct the config. If"
        f" it is meant, accept it with nbkp lock --sync {sync}"
    )


def _end(result: LockResult, request: LockRequest) -> str:
    left = "" if result.is_done else " See above what is left."
    if not result.looks:
        return "The config has no volumes."
    if not (result.update.changes or request.is_reset):
        return f"{request.lock_file} has nothing to add.{left}"
    if request.dry_run:
        return f"Nothing was changed. To record it, leave out --dry-run.{left}"
    return f"Recorded in {request.lock_file}.{left}"


def lock_json(result: LockResult, request: LockRequest) -> dict[str, object]:
    """Return the ``-o json`` output of the whole command."""
    return {
        **({"dry_run": True} if request.dry_run else {}),
        "lock_file": str(request.lock_file),
        "volumes": [
            {
                "volume": look.volume_slug,
                "status": look.kind,
                "path": look.path,
                "detail": look.detail,
                "places": [
                    {
                        "kind": "volume" if place.is_volume else "sync-endpoint",
                        "name": place.name,
                        "path": place.path,
                        "status": place.found.status,
                        "other_name": place.found.other_name,
                    }
                    for place in look.places
                ],
            }
            for look in result.looks
        ],
        "cloud_folders": [
            {
                "sync": folder.sync_slug,
                "status": folder.look.found.status if folder.look is not None else None,
                "folder": str(folder.look.folder) if folder.look is not None else None,
                "detail": _unanswered(folder) if folder.look is None else None,
                "cannot_share_with": [
                    other
                    for other, _ in (folder.look.unshareable if folder.look else ())
                ],
            }
            for folder in result.folders
        ],
        "changes": [
            {"kind": c.kind, "name": str(c.name), "sources": list(c.sources)}
            for c in result.update.changes
        ],
        "source_conflicts": [
            {
                "destination": str(c.destination),
                "syncs": list(c.syncs),
                "locked_sources": list(c.locked),
            }
            for c in result.update.sources
        ],
        "forgotten": list(result.forgotten.gone),
        "changed": list(result.forgotten.changed),
    }


def leftovers_message(left: Leftovers) -> str:
    """Return what the lock has and the config does not, and what to do."""
    return (
        f"{LOCK_FILE} has what the config does not: {_named(left)}. Was something"
        " renamed or removed? If so, run nbkp lock --prune. If not, this may be the"
        " lock of another config"
    )


def format_pruned(left: Leftovers, *, dry_run: bool) -> Text:
    """Return the line for what was removed from the lock."""
    if not left:
        return line(Severity.OK, f"{LOCK_FILE} has nothing that the config does not")
    done = "would remove" if dry_run else "removed"
    return line(Severity.OK, f"{done} {_named(left)} from {LOCK_FILE}")


def _listed(names: Iterable[object]) -> str:
    return ", ".join(map(str, names))


def _named(left: Leftovers) -> str:
    return "; ".join(
        [
            *([f"volumes {', '.join(left.volumes)}"] if left.volumes else []),
            *(
                [f"sync endpoints {', '.join(left.endpoints)}"]
                if left.endpoints
                else []
            ),
            *([f"cloud folders {_listed(left.folders)}"] if left.folders else []),
            *(
                [
                    f"sources of {_listed(left.sources)} that no sync copies there",
                ]
                if left.sources
                else []
            ),
        ],
    )


def leftovers_json(left: Leftovers, *, dry_run: bool = False) -> dict[str, object]:
    """Return the ``-o json`` output for what is left over, or was removed."""
    return {
        **({"dry_run": True} if dry_run else {}),
        "volumes": list(left.volumes),
        "sync_endpoints": list(left.endpoints),
        "cloud_folders": [str(folder) for folder in left.folders],
        "sources": {
            str(slug): [str(place_id) for place_id in gone]
            for slug, gone in left.sources.items()
        },
    }
