"""What the checks before a run say of the lock: what is new, and what conflicts."""

from rich.console import RenderableType
from rich.text import Text

from nbkp.config import (
    BaseSyncConfig,
    Config,
    Repository,
    ServiceSource,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)
from nbkp.fsprotocol import VOLUME_SENTINEL
from nbkp.identity.findings import (
    IdentityFindings,
    RecordingKind,
    VolumeProblem,
    volume_problem,
)
from nbkp.identity.lock_update import LockChange
from nbkp.identity.look import VolumeLook, VolumeLookKind
from nbkp.identity.output.lock import place_conflict, source_conflict
from nbkp.identity.output.places import line, look_refusal, titled
from nbkp.identity.output.services import (
    service_conflict,
    service_conflicts,
    unshareable_with,
)
from nbkp.lockfile import LOCK_FILE
from nbkp.policy import Severity


def volume_conflict_message(findings: IdentityFindings | None, slug: VolumeSlug) -> str:
    """Return why no sync may use the volume *slug*, and what to do."""
    look = findings.look_of(slug) if findings is not None else None
    if findings is None or look is None:
        return f"{slug} could not be told from another drive: see nbkp lock --dry-run"
    conflict = findings.volume_conflict(slug)
    return place_conflict(conflict) if conflict is not None else _refusal(look)


def _refusal(look: VolumeLook) -> str:
    """Return why a volume whose sentinel is there could not be looked at."""
    match look.kind:
        case VolumeLookKind.NOT_MOUNTED:
            return (
                f"{look.path} has a {VOLUME_SENTINEL}, but the drive is not mounted"
                " there. Look at what is in that folder, delete its"
                f" {VOLUME_SENTINEL}, then mount the drive"
            )
        case _:
            return look_refusal(look.kind, look)


def endpoint_conflict_message(
    findings: IdentityFindings | None,
    slug: SyncEndpointSlug,
) -> str:
    """Return why no sync may use the folder of *slug*, and what to do."""
    conflict = findings.endpoint_conflicts.get(slug) if findings is not None else None
    return (
        place_conflict(conflict)
        if conflict is not None
        else f"{slug} could not be told from another folder: see nbkp lock --dry-run"
    )


def source_conflict_message(
    findings: IdentityFindings | None,
    slug: SyncEndpointSlug,
) -> str:
    """Return why the destination *slug* may not get its source, and what to do."""
    conflict = findings.source_conflicts.get(slug) if findings is not None else None
    return (
        source_conflict(conflict)
        if conflict is not None
        else f"{slug} is the copy of something else: see nbkp lock --dry-run"
    )


def source_conflict_message_of(
    findings: IdentityFindings | None,
    sync: BaseSyncConfig,
    config: Config,
) -> str:
    """Return why *sync* may not copy to its service, and what to do."""
    conflict = (
        findings.source_conflict_of(sync, config) if findings is not None else None
    )
    return (
        source_conflict(conflict)
        if conflict is not None
        else "its destination is the copy of something else: see nbkp lock --dry-run"
    )


def service_conflict_message(findings: IdentityFindings | None, slug: SyncSlug) -> str:
    """Return why the sync *slug* may not use its service, and what to do."""
    look = findings.service_conflict(slug) if findings is not None else None
    return (
        service_conflict(look)
        if look is not None
        else "its folder or repository could not be told from another: see nbkp lock"
        " --dry-run"
    )


def format_identity(
    findings: IdentityFindings | None,
    *,
    dry_run: bool,
) -> list[RenderableType]:
    """Return what is new to the lock, then what conflicts with it, if anything."""
    if findings is None:
        return []
    severity = Severity.WARNING if dry_run else Severity.ERROR
    sections = [
        *([_new_places(findings)] if findings.update.changes else []),
        *(
            [titled(f"Conflicts with {LOCK_FILE}:", _conflicts(findings, severity))]
            if findings.has_conflicts
            else []
        ),
    ]
    return [part for section in sections for part in (Text(""), section)]


def _new_places(findings: IdentityFindings) -> Text:
    """Return what the lock gets. In few lines, as the first run has all of it."""
    match findings.recording.kind:
        case RecordingKind.RECORDED:
            severity, title = Severity.OK, f"Recorded in {LOCK_FILE}:"
        case RecordingKind.LEFT_OUT:
            severity, title = (
                Severity.OK,
                f"New to {LOCK_FILE}, and recorded by the next run:",
            )
        case RecordingKind.FAILED:
            severity, title = (
                Severity.ERROR,
                f"Could not be written to {LOCK_FILE} ({findings.recording.detail}):",
            )
    changes = findings.update.changes
    kinds = {
        "volumes": [c.name for c in changes if c.is_volume],
        "folders": [
            c.name
            for c in changes
            if not (c.is_volume or c.sources or _is_whole_service(c))
        ],
        "services": [c.name for c in changes if _is_whole_service(c) and not c.sources],
        "copies": [
            f"{c.name} (of {', '.join(c.sources)})" for c in changes if c.sources
        ],
    }
    return titled(
        title,
        [
            line(severity, f"{kind}: {', '.join(map(str, names))}")
            for kind, names in kinds.items()
            if names
        ],
    )


def _is_whole_service(change: LockChange) -> bool:
    return isinstance(change.name, Repository | ServiceSource)


def _conflicts(findings: IdentityFindings, severity: Severity) -> list[Text]:
    problems = [(look, volume_problem(look)) for look in findings.looks]
    return [
        *(
            line(
                Severity.ERROR if problem is VolumeProblem.UNKNOWN else severity,
                f"{look.volume_slug}:"
                f" {volume_conflict_message(findings, look.volume_slug)}",
            )
            for look, problem in problems
            if problem is not None
        ),
        *(
            line(severity, f"{conflict.volume_slug}: {place_conflict(conflict)}")
            for conflict in findings.endpoint_conflicts.values()
        ),
        *(line(severity, text) for text in service_conflicts(findings.update.services)),
        *(line(severity, source_conflict(c)) for c in findings.update.sources),
    ]


def identity_json(findings: IdentityFindings) -> dict[str, object]:
    """Return what the lock gets and what conflicts with it, for ``-o json``."""
    return {
        "recording": findings.recording.kind,
        "new": [
            {"kind": c.kind, "name": str(c.name), "sources": list(c.sources)}
            for c in findings.update.changes
        ],
        "conflicts": [
            *(
                {
                    "volume": look.volume_slug,
                    "status": look.kind,
                    "message": volume_conflict_message(findings, look.volume_slug),
                }
                for look in findings.looks
                if volume_problem(look) is not None
                and findings.volume_conflict(look.volume_slug) is None
            ),
            *(
                {
                    "volume": c.volume_slug,
                    **({} if c.look.is_volume else {"sync_endpoint": c.look.name}),
                    "status": c.look.found.status,
                    "message": place_conflict(c),
                }
                for c in findings.update.places
            ),
            *(
                {
                    "sync": look.sync_slug,
                    "on_service": str(look.end),
                    "status": look.found.status,
                    "cannot_share_with": unshareable_with(look),
                    "message": "; ".join(service_conflicts([look])),
                }
                for look in findings.update.services
            ),
            *(
                {
                    "destination": str(c.destination),
                    "status": "another-source",
                    "syncs": list(c.syncs),
                    "message": source_conflict(c),
                }
                for c in findings.update.sources
            ),
        ],
    }
