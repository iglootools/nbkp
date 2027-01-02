"""Giving an id to the volumes and folders that have none, and preparing them."""

from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum, auto
from uuid import UUID, uuid4

from nbkp.config import SyncEndpointSlug, VolumeSlug, is_identified
from nbkp.identity.drives import look_closely
from nbkp.identity.look import (
    AWAY,
    PlaceLook,
    StepResult,
    StepsError,
    Surroundings,
    VolumeDrive,
    VolumeLook,
    VolumeLookKind,
    run_steps,
)
from nbkp.identity.places import FoundPlace, PlaceStatus
from nbkp.identity.script import StepOutcome
from nbkp.remote.errors import describe_error, ssh_connection_errors
from nbkp.sentinel import (
    Sentinel,
    UnknownSentinelError,
    parse_sentinel,
    render_sentinel,
)


class LeftOut(StrEnum):
    """Why a place only gets an id when a person names it."""

    UNIDENTIFIED = auto()
    """The config does not say which drive it is on."""
    LOST_ID = auto()
    """The lock has an id for it, and it has none: it may be another drive."""
    NOT_UNDERSTOOD = auto()
    HAS_FILES = auto()
    """It is a destination, and a sync deletes what its source does not have."""


WAITING = frozenset({LeftOut.UNIDENTIFIED, LeftOut.HAS_FILES})
"""Those that are expected the first time, and only wait for a person to look."""

_MISTAKES = frozenset(
    {
        PlaceStatus.ANOTHER,
        PlaceStatus.OF_ANOTHER_NAME,
        PlaceStatus.TWO_IDS,
        PlaceStatus.UNREADABLE,
    },
)
"""What says that a place is not the one of the config, or may not be."""

_TO_DO = frozenset({StepOutcome.MISSING, StepOutcome.STALE})
_DONE = frozenset(
    {StepOutcome.THERE, StepOutcome.CREATED, StepOutcome.UPDATED, *_TO_DO},
)
_STOPS = frozenset({StepOutcome.NO_FOLDER, StepOutcome.EMPTY, StepOutcome.FAILED})


@dataclass(frozen=True)
class PlaceInit:
    """What became of a volume itself, or of a folder of it."""

    name: VolumeSlug | SyncEndpointSlug
    is_volume: bool
    path: str
    """Relative to the volume."""
    found: FoundPlace
    place_id: UUID | None = None
    """The id it has now, or would get. ``None`` when a person has to decide."""
    left_out: LeftOut | None = None
    names: tuple[str, ...] = ()
    """The first files of a destination that has no id."""
    steps: tuple[StepResult, ...] = ()

    @property
    def is_mistaken(self) -> bool:
        """Return whether it stops all of its volume, as not what the config says."""
        return self.found.status in _MISTAKES or any(
            step.outcome in _STOPS for step in self.steps
        )

    @property
    def is_done(self) -> bool:
        """Return whether nothing is left to do about it."""
        return self.place_id is not None and all(s.outcome in _DONE for s in self.steps)

    @property
    def has_changes(self) -> bool:
        """Return whether something of it is created, or would be."""
        return self.place_id is not None and any(
            step.outcome in _DONE - {StepOutcome.THERE} for step in self.steps
        )


@dataclass(frozen=True)
class VolumeInit:
    """What ``nbkp init`` found, or did, on one volume."""

    volume_slug: VolumeSlug
    kind: VolumeLookKind
    path: str | None = None
    places: tuple[PlaceInit, ...] = ()
    detail: str | None = None
    drive: VolumeDrive | None = None

    @property
    def is_stopped(self) -> bool:
        """Return whether nothing may be written to it until something is corrected."""
        return any(place.is_mistaken for place in self.places)

    @property
    def steps(self) -> tuple[StepResult, ...]:
        """Return the steps of all its places."""
        return tuple(step for place in self.places for step in place.steps)


def init_failed(results: Sequence[VolumeInit], *, can_wait: bool = False) -> bool:
    """
    Return whether something is left that nbkp cannot do, or not without a name.

    With *can_wait*, not what only waits for a person to look at it.
    """
    return any(
        result.kind not in {VolumeLookKind.READY, *AWAY}
        or not all(
            place.is_done or (can_wait and place.left_out in WAITING)
            for place in result.places
        )
        for result in results
    )


@dataclass(frozen=True)
class Consent:
    """What a person agreed to, other than by naming it."""

    existing_files: bool = False
    """Destinations that have files already."""


def init_volumes(
    around: Surroundings,
    *,
    apply: bool,
    consent: Consent | None = None,
    new_id: Callable[[], UUID] = uuid4,
    on_result: Callable[[VolumeInit], None] = lambda _: None,
) -> list[VolumeInit]:
    """
    Return what the places of the scope need, and see to it on *apply*.

    The drives must be mounted, with their paths in the config. *on_result* gets what
    became of each volume.
    """
    work = _Work(around, apply, consent or Consent(), new_id)
    results: list[VolumeInit] = []
    for look in look_closely(around):
        result = _init(look, work)
        results.append(result)
        on_result(result)
    return results


@dataclass(frozen=True)
class _Work:
    around: Surroundings
    apply: bool
    consent: Consent
    new_id: Callable[[], UUID]


def _init(look: VolumeLook, work: _Work) -> VolumeInit:
    places = tuple(_decide_all(look.places, work))
    found = VolumeInit(
        look.volume_slug,
        look.kind,
        look.path,
        places,
        look.detail,
        look.drive,
    )
    if not work.apply or found.is_stopped:
        return found
    try:
        return replace(found, places=tuple(_carry_out(look, places, work)))
    except StepsError as e:
        return replace(found, kind=e.kind, places=(), detail=e.detail)
    except ssh_connection_errors() as e:
        unreachable, detail = VolumeLookKind.UNREACHABLE, describe_error(e)
        return replace(found, kind=unreachable, places=(), detail=detail)


def _carry_out(
    look: VolumeLook,
    places: Sequence[PlaceInit],
    work: _Work,
) -> Iterator[PlaceInit]:
    """Do what is left to do in *places*, and yield what became of them."""
    steps = [
        s.step
        for place in places
        if place.place_id is not None
        for s in place.steps
        if s.outcome in _TO_DO
    ]
    volume = work.around.config.volumes[look.volume_slug]
    results = iter(
        run_steps(volume, look, steps, work.around, apply=True) if steps else [],
    )
    for place in places:
        if place.place_id is None:
            yield place
        else:
            done = (next(results) if s.outcome in _TO_DO else s for s in place.steps)
            yield replace(place, steps=tuple(done))


def _decide_all(looks: Sequence[PlaceLook], work: _Work) -> list[PlaceInit]:
    """Return what to do about a volume, then about the folders on it."""
    places = [_decide(look, work) for look in looks]
    # The folders of a drive that may be another one are not those of this one.
    return places if places and places[0].place_id is not None else places[:1]


def _decide(look: PlaceLook, work: _Work) -> PlaceInit:
    """Return whether *look* gets an id, and the steps that see to it."""
    names = tuple(name for step in look.steps for name in step.names)
    place = PlaceInit(
        look.name,
        look.is_volume,
        look.path,
        look.found,
        names=names,
        steps=look.steps,
    )
    if look.found.status in _MISTAKES:
        return replace(place, steps=())
    left_out = _left_out(look, work, has_files=bool(names))
    if left_out is not None:
        return replace(place, left_out=left_out)
    place_id = look.found.found_id or work.new_id()
    return replace(
        place,
        place_id=place_id,
        steps=tuple(
            _marking(step, place_id) if step.step.is_marker else step
            for step in look.steps
        ),
    )


def _left_out(look: PlaceLook, work: _Work, *, has_files: bool) -> LeftOut | None:
    """Return why *look* needs its name, ``None`` when it was given or is not needed."""
    scope, config = work.around.scope, work.around.config
    named: Collection[str] = (
        scope.named_volumes if look.is_volume else scope.named_endpoints
    )
    # To name a drive says nothing of the files that are in a folder of it.
    may_have_files = work.consent.existing_files or look.name in scope.synced_endpoints
    if has_files and not may_have_files:
        return LeftOut.HAS_FILES
    if look.name in named:
        return None
    match look.found.status:
        case PlaceStatus.LOST_ID:
            return LeftOut.LOST_ID
        case PlaceStatus.NOT_UNDERSTOOD:
            return LeftOut.NOT_UNDERSTOOD
        case PlaceStatus.WITHOUT_ID if look.is_volume and not is_identified(
            VolumeSlug(look.name),
            config.volumes,
        ):
            return LeftOut.UNIDENTIFIED
        case _:
            return None


def _marking(result: StepResult, place_id: UUID) -> StepResult:
    """Return *result* with what its marker has to say."""
    # A marker that has an id is never written again.
    is_stale = result.outcome is StepOutcome.THERE and not _has_id(result.said)
    return replace(
        result,
        step=result.step.saying(render_sentinel(Sentinel(id=place_id))),
        outcome=StepOutcome.STALE if is_stale else result.outcome,
    )


def _has_id(text: str) -> bool:
    try:
        return parse_sentinel(text) is not None
    except UnknownSentinelError:
        return False
