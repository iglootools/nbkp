"""
Looking at the drives and folders of the config, without changing them.

``nbkp init``, ``nbkp lock`` and the checks before a run start from this: whether each
volume is the drive that the config says, and what the sentinels on it say.
"""

from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum, auto
from uuid import UUID

from nbkp.config import (
    Config,
    InPlaceSnapshotSyncConfig,
    RepositorySyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    Volume,
    VolumeSlug,
    is_same_drive,
)
from nbkp.disks import (
    DeviceProbeError,
    DriveCheckKind,
    check_failed,
    engine_of,
    read_drive,
)
from nbkp.identity.places import FoundPlace, PlaceStatus, identify
from nbkp.identity.scope import Scope
from nbkp.identity.script import (
    WRONG_PLACE_EXIT,
    Step,
    StepOutcome,
    destination_steps,
    generate_script,
    locate_script,
    source_steps,
    volume_step,
)
from nbkp.lockfile import Lock, LockedPlace
from nbkp.mountengine.attached import Lineage
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints, location_excluded
from nbkp.remote.errors import describe_error, ssh_connection_errors


class VolumeLookKind(StrEnum):
    """Whether a volume could be looked at and, if not, why."""

    READY = auto()
    """See its places."""
    NOT_MOUNTED = auto()
    WRONG_DRIVE = auto()
    """Its drive is not what the config says."""
    NO_FOLDER = auto()
    """Nothing is at its path."""
    ON_SYSTEM_DISK = auto()
    """It is on the disk of the system, as is every path where nothing is mounted."""
    MOVED = auto()
    """Another disk was there right after."""
    UNREACHABLE = auto()
    FAILED = auto()


AWAY = frozenset({VolumeLookKind.NOT_MOUNTED, VolumeLookKind.UNREACHABLE})
"""The volumes that are not there now, which is not a failure."""


@dataclass(frozen=True)
class StepResult:
    """What became of a step, with the error when it failed."""

    step: Step
    outcome: StepOutcome
    error: str = ""
    said: str = ""
    """What a marker that is there says."""
    names: tuple[str, ...] = ()
    """The first files of a destination that has no id."""


@dataclass(frozen=True)
class PlaceLook:
    """What is at a volume itself, or at a folder of it."""

    name: VolumeSlug | SyncEndpointSlug
    is_volume: bool
    path: str
    """Relative to the volume."""
    found: FoundPlace
    locked_id: UUID | None
    """The id that the lock has for its name."""
    steps: tuple[StepResult, ...] = ()


@dataclass(frozen=True)
class VolumeDrive:
    """What a person can recognize the drive of a volume by."""

    location: str
    """The device that is mounted there, then the mountpoint."""
    devices: Lineage
    """The device, after those that hold it. Empty when the host does not list it."""
    size: int
    """In bytes, as is what is free."""
    free: int
    folders: tuple[str, ...]
    """The names of the first ones at the path of the volume."""
    has_more_folders: bool


@dataclass(frozen=True)
class VolumeLook:
    """What was found on one volume."""

    volume_slug: VolumeSlug
    kind: VolumeLookKind
    path: str | None = None
    places: tuple[PlaceLook, ...] = ()
    """The volume itself, then the folders on it."""
    detail: str | None = None
    location: str = ""
    """Where :attr:`path` led, for :func:`run_steps`."""
    drive: VolumeDrive | None = None
    """Only read for a person to see, by :mod:`.drives`."""


@dataclass(frozen=True)
class Surroundings:
    """What every volume is looked at with."""

    config: Config
    resolved: ResolvedEndpoints
    scope: Scope
    lock: Lock
    system_disk: Collection[VolumeSlug] = ()
    """The volumes that are meant to be on the disk of the system."""
    only_markers: bool = False
    """Leave out the folders and the snapshot layout that the syncs need."""
    platform: str | None = None
    """That of the machine nbkp runs on, whose disks are not read without it."""
    run: VolumeCommandRunner = run_on_volume


def look_at_volumes(around: Surroundings) -> Iterator[VolumeLook]:
    """
    Yield what is on each volume of the scope, whose drives must be mounted.

    One after the other, as what one volume is tells that another one is not it.
    """
    seen: list[VolumeLook] = []
    for slug in around.scope.volumes:
        look = look_at_volume(around.config.volumes[slug], seen, around)
        seen.append(look)
        yield look


def look_at_volume(
    volume: Volume,
    before: Collection[VolumeLook],
    around: Surroundings,
) -> VolumeLook:
    """Return what is on *volume*, after the looks *before* it at other ones."""
    seen = [found for look in before for found in _ids_of(look.places)]
    return _look_at(volume, seen, around)


_TAKEN = frozenset({PlaceStatus.LOCKED, PlaceStatus.NOT_LOCKED, PlaceStatus.ANOTHER})


def _ids_of(places: Sequence[PlaceLook]) -> list[tuple[str, UUID]]:
    return [
        (place.name, place.found.found_id)
        for place in places
        if place.found.status in _TAKEN and place.found.found_id is not None
    ]


class StepsError(Exception):
    """The script stopped before its end."""

    def __init__(self, kind: VolumeLookKind, detail: str | None = None) -> None:
        """Build the error from what it says of the volume."""
        super().__init__(kind, detail)
        self.kind = kind
        self.detail = detail


def run_steps(
    volume: Volume,
    look: VolumeLook,
    steps: Sequence[Step],
    around: Surroundings,
    *,
    apply: bool,
) -> list[StepResult]:
    """
    Return what there is to do about *steps*, or what was done on *apply*.

    Raises :class:`StepsError` when the volume is not where *look* saw it, and the
    errors of an SSH connection.
    """
    script = generate_script(look.path or "", look.location, steps, apply=apply)
    command = ["sh", "-c", script]
    done = around.run(command, volume, around.resolved, idempotent=not apply)
    match done.returncode:
        case 0:
            return _read_results(steps, done.stdout)
        case code if code == WRONG_PLACE_EXIT:
            raise StepsError(VolumeLookKind.MOVED)
        case _:
            raise StepsError(VolumeLookKind.FAILED, done.stderr.strip())


@dataclass(frozen=True)
class _Subject:
    """A place to look at, and what it needs."""

    name: VolumeSlug | SyncEndpointSlug
    is_volume: bool
    path: str
    steps: tuple[Step, ...]
    locked_id: UUID | None
    same: frozenset[str]
    """The names that the config has for this same place."""


def _subjects(volume: Volume, around: Surroundings) -> Iterator[_Subject]:
    """Yield *volume*, then the folders of it to look at."""
    config, scope, lock = around.config, around.scope, around.lock
    same = frozenset(
        slug
        for slug, other in config.volumes.items()
        if slug == volume.slug or is_same_drive(volume, other)
    )
    yield _Subject(
        volume.slug,
        is_volume=True,
        path=".",
        steps=(volume_step(),),
        locked_id=_id_in(lock.volumes, volume.slug),
        same=same,
    )
    for slug, endpoint in config.sync_endpoints.items():
        if endpoint.volume == volume.slug and slug in scope.endpoints:
            steps = _endpoint_steps(endpoint, scope, config)
            yield _Subject(
                slug,
                is_volume=False,
                path=endpoint.subdir or ".",
                steps=tuple(s for s in steps if s.is_marker or not around.only_markers),
                locked_id=_id_in(lock.sync_endpoints, slug),
                same=frozenset(
                    other
                    for other, found in config.sync_endpoints.items()
                    if found.volume in same and found.subdir == endpoint.subdir
                ),
            )


def _id_in[Slug](places: Mapping[Slug, LockedPlace], slug: Slug) -> UUID | None:
    return places[slug].id if slug in places else None


def _endpoint_steps(endpoint: SyncEndpoint, scope: Scope, config: Config) -> list[Step]:
    is_source = any(config.source_slug(s) == endpoint.slug for s in scope.syncs)
    writing = [s for s in scope.syncs if config.destination_slug(s) == endpoint.slug]
    if not writing:
        return source_steps(endpoint.subdir or ".") if is_source else []
    captured_by = next(
        (
            config.sync_endpoints[sync.destination].snapshot_mode
            for sync in scope.syncs
            if isinstance(sync, InPlaceSnapshotSyncConfig)
            and sync.source == endpoint.slug
        ),
        "none",
    )
    return destination_steps(
        endpoint,
        is_source=is_source,
        # Nothing that is next to a repository is deleted, nor what is in it.
        keeps_files=all(isinstance(s, RepositorySyncConfig) for s in writing),
        captured_by=captured_by,
    )


@dataclass(frozen=True)
class _Place:
    """Where the path of a volume leads, as :func:`locate_script` says."""

    real_path: str
    location: str
    system: frozenset[str]
    has_id: bool

    @property
    def is_mountpoint(self) -> bool:
        return self.location.endswith(f" {self.real_path}")


def _look_at(
    volume: Volume,
    seen: Collection[tuple[str, UUID]],
    around: Surroundings,
) -> VolumeLook:
    slug = volume.slug
    if location_excluded(volume, around.resolved):
        return VolumeLook(slug, VolumeLookKind.UNREACHABLE, detail="excluded")
    try:
        # First: a disk that holds another drive is not a drive that is away.
        drive = read_drive(volume, around.resolved, run=around.run)
        if drive is not None and check_failed([drive]):
            # Not read is not wrong: its error says more.
            kind = (
                VolumeLookKind.WRONG_DRIVE
                if drive.kind is DriveCheckKind.CHECKED
                else VolumeLookKind.FAILED
            )
            return VolumeLook(slug, kind, volume.path, detail=drive.detail)
        if volume.path is None:
            return VolumeLook(slug, VolumeLookKind.NOT_MOUNTED)
        # Before the UUID is looked up: the script then finds the same place, or stops.
        place = _locate(volume, volume.path, around)
        if place is None:
            return VolumeLook(slug, VolumeLookKind.NO_FOLDER, volume.path)
        refusal = _refusal(volume, place, around)
        if refusal is not None:
            return VolumeLook(slug, refusal, volume.path)
        look = VolumeLook(
            slug,
            VolumeLookKind.READY,
            volume.path,
            location=place.location,
        )
        subjects = list(_subjects(volume, around))
        steps = [step for subject in subjects for step in subject.steps]
        results = run_steps(volume, look, steps, around, apply=False)
    except DeviceProbeError as e:
        return VolumeLook(slug, VolumeLookKind.FAILED, volume.path, detail=str(e))
    except StepsError as e:
        return VolumeLook(slug, e.kind, volume.path, detail=e.detail)
    except ssh_connection_errors() as e:
        detail = describe_error(e)
        return VolumeLook(slug, VolumeLookKind.UNREACHABLE, detail=detail)
    return replace(look, places=tuple(_tell(subjects, results, seen, around)))


def _tell(
    subjects: Sequence[_Subject],
    results: Sequence[StepResult],
    seen: Collection[tuple[str, UUID]],
    around: Surroundings,
) -> list[PlaceLook]:
    """Return which place each of *subjects* is, from the *results* of their steps."""
    found = iter(results)
    places: list[PlaceLook] = []
    # In turn: a folder copied with its marker has the id of another one.
    for subject in subjects:
        steps = tuple(next(found) for _ in subject.steps)
        others = [*_locked(around), *seen, *_ids_of(places)]
        places.append(
            PlaceLook(
                subject.name,
                subject.is_volume,
                subject.path,
                _found(
                    steps,
                    subject.locked_id,
                    [(name, i) for name, i in others if name not in subject.same],
                ),
                subject.locked_id,
                steps,
            ),
        )
    return places


def _locked(around: Surroundings) -> list[tuple[str, UUID]]:
    """Return the ids of the lock whose names the config still has."""
    config, lock = around.config, around.lock
    return [
        *((s, p.id) for s, p in lock.volumes.items() if s in config.volumes),
        *(
            (s, p.id)
            for s, p in lock.sync_endpoints.items()
            if s in config.sync_endpoints
        ),
    ]


def _found(
    steps: Sequence[StepResult],
    locked_id: UUID | None,
    others: Collection[tuple[str, UUID]],
) -> FoundPlace:
    markers = [step for step in steps if step.step.is_marker]
    if any(marker.outcome is StepOutcome.FAILED for marker in markers):
        return FoundPlace(PlaceStatus.UNREADABLE)
    return identify([marker.said for marker in markers], locked_id, others)


def _locate(volume: Volume, path: str, around: Surroundings) -> _Place | None:
    """Return where *path* leads, ``None`` when nothing is there."""
    command = ["sh", "-c", locate_script(), "sh", path]
    done = around.run(command, volume, around.resolved, idempotent=True)
    match done.returncode, done.stdout.splitlines():
        case 0, [real_path, location, root, home, has_id] if location:
            return _Place(
                real_path=real_path,
                location=location,
                system=frozenset({root, home}),
                has_id=has_id == "yes",
            )
        case 0, _:
            message = "df"
            raise DeviceProbeError(message, 0, f"it does not say where {path} is")
        case _:
            return None


def _refusal(
    volume: Volume,
    place: _Place,
    around: Surroundings,
) -> VolumeLookKind | None:
    """Return why *place* cannot be *volume*, ``None`` when it is."""
    if volume.mount is None:
        # Its id says that somebody already told it from an empty mountpoint.
        is_meant = place.has_id or volume.slug in around.system_disk
        if is_meant or place.location not in place.system:
            return None
        return VolumeLookKind.ON_SYSTEM_DISK
    state = engine_of(volume.mount).check(
        volume,
        around.resolved,
        tools=None,
        observation=None,
        run=around.run,
    )
    is_there = (
        state.mounted is True
        and state.effective_path in {volume.path, place.real_path}
        and place.is_mountpoint
    )
    return None if is_there else VolumeLookKind.NOT_MOUNTED


def _read_results(steps: Sequence[Step], output: str) -> list[StepResult]:
    """Return what the script said, which is one or more lines for each step."""
    lines = [[*line.split(" ", 2), "", ""][:3] for line in output.splitlines()]

    def told(number: int, kind: str) -> list[str]:
        return [text for n, what, text in lines if int(n) == number and what == kind]

    outcomes = {
        int(n): (StepOutcome(what), text.strip())
        for n, what, text in lines
        if what not in _EXTRA
    }
    return [
        StepResult(
            step,
            *outcomes.get(number, (StepOutcome.FAILED, "")),
            said="\n".join(told(number, "content")),
            names=tuple(told(number, "holds")),
        )
        for number, step in enumerate(steps)
    ]


_EXTRA = frozenset({"content", "holds"})
