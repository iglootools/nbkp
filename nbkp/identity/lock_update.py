"""
What becomes of ``nbkp.lock``, from what was found on the drives and the config.

Only ids and sources decide: never what the files of a folder are.
"""

from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum, auto
from uuid import UUID, uuid4

from nbkp.config import (
    Config,
    RcloneSyncConfig,
    RepositoryService,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)
from nbkp.identity.cloud import FolderLook, folder_of
from nbkp.identity.look import PlaceLook, VolumeLook
from nbkp.identity.places import PlaceStatus
from nbkp.identity.scope import Scope
from nbkp.identity.services import (
    RepositoryLook,
    ServiceLook,
    destination_end,
    source_end,
    tell_all,
)
from nbkp.lockfile import (
    CloudFolder,
    EndSlug,
    Lock,
    Repository,
    RepositoryId,
)


class SourcesStatus(StrEnum):
    """What the sources of a destination are, next to those that the lock has."""

    SAME = auto()
    MORE = auto()
    """Another one joined them."""
    LEFT_OVER = auto()
    """One of them has no sync any more, and the others still do."""
    REPLACED = auto()
    """One of them has no sync any more, and there is another one."""


def compare_sources(
    locked: Collection[UUID],
    current: Collection[UUID],
    *,
    has_unknown: bool = False,
) -> SourcesStatus:
    """
    Return what the *current* sources of a destination are next to the *locked* ones.

    *has_unknown* says that there is another one, whose id is not known.
    """
    gone, more = set(locked) - set(current), set(current) - set(locked)
    if not current and not has_unknown:
        # Without a sync, the folder is still the copy of what it was.
        return SourcesStatus.SAME
    elif not gone:
        return SourcesStatus.MORE if more else SourcesStatus.SAME
    else:
        # Something may have taken the place of the one that is gone.
        is_replaced = bool(more) or has_unknown
        return SourcesStatus.REPLACED if is_replaced else SourcesStatus.LEFT_OVER


@dataclass(frozen=True)
class ConfigSources:
    """What the syncs of the config copy to one destination."""

    syncs: tuple[SyncSlug, ...] = ()
    ids: frozenset[UUID] = frozenset()
    has_unknown: bool = False
    """Whether one of them has no id in the lock, such as a drive that is away."""


def sources_of(config: Config, lock: Lock) -> dict[EndSlug, ConfigSources]:
    """Return the sources of each destination, also of the syncs that are disabled."""
    sources: dict[EndSlug, ConfigSources] = {}
    for sync in config.syncs.values():
        destination, source = destination_end(sync, config), source_end(sync, config)
        if destination is None:
            continue
        before = sources.get(destination, ConfigSources())
        place = lock.end(source) if source is not None else None
        sources[destination] = ConfigSources(
            (*before.syncs, sync.slug),
            before.ids | ({place.id} if place is not None else set()),
            before.has_unknown or place is None,
        )
    return sources


@dataclass(frozen=True)
class Leftovers:
    """What the lock has, and the config does not."""

    volumes: tuple[VolumeSlug, ...] = ()
    endpoints: tuple[SyncEndpointSlug, ...] = ()
    folders: tuple[CloudFolder, ...] = ()
    repositories: tuple[Repository, ...] = ()
    sources: Mapping[EndSlug, tuple[UUID, ...]] = field(default_factory=dict)
    """By destination, those that no sync copies there any more."""

    def __bool__(self) -> bool:
        """Return whether there is anything."""
        return any(
            (
                self.volumes,
                self.endpoints,
                self.folders,
                self.repositories,
                self.sources,
            ),
        )


def leftovers(config: Config, lock: Lock) -> Leftovers:
    """Return what *lock* has and *config* does not, which needs no drive to tell."""
    used = {
        folder_of(sync, config)
        for sync in config.syncs.values()
        if isinstance(sync, RcloneSyncConfig)
    }
    return Leftovers(
        volumes=tuple(s for s in lock.volumes if s not in config.volumes),
        endpoints=tuple(
            s for s in lock.sync_endpoints if s not in config.sync_endpoints
        ),
        folders=tuple(f for f in lock.cloud_folders if f not in used),
        repositories=tuple(
            repository
            for repository in lock.repositories
            if not isinstance(
                config.services.get(repository.service),
                RepositoryService,
            )
        ),
        sources={
            slug: gone
            for slug, current in sources_of(config, lock).items()
            if (place := lock.end(slug)) is not None
            and compare_sources(
                place.sources,
                current.ids,
                has_unknown=current.has_unknown,
            )
            is SourcesStatus.LEFT_OVER
            and (gone := tuple(i for i in place.sources if i not in current.ids))
        },
    )


def prune(lock: Lock, left: Leftovers) -> Lock:
    """Return *lock* without what is *left* over."""
    for slug, gone in left.sources.items():
        place = lock.end(slug)
        kept = [i for i in place.sources if i not in gone] if place is not None else []
        lock = lock.with_sources(slug, kept)
    return lock.without(
        left.volumes,
        [*left.endpoints, *left.folders, *left.repositories],
    )


class ChangeKind(StrEnum):
    """What becomes of an entry of the lock."""

    ADDED = auto()
    ACCEPTED = auto()
    """It gets another id, as a person named it."""
    SOURCES_ADDED = auto()
    SOURCES_ACCEPTED = auto()
    """It becomes the copy of something else, as a person named its sync."""


@dataclass(frozen=True)
class LockChange:
    """One entry that changes."""

    kind: ChangeKind
    name: VolumeSlug | EndSlug
    is_volume: bool = False
    sources: tuple[str, ...] = ()
    """The names of the sources that it gets."""


@dataclass(frozen=True)
class PlaceConflict:
    """A place that cannot be recorded as it is."""

    volume_slug: VolumeSlug
    volume_path: str | None
    look: PlaceLook


@dataclass(frozen=True)
class SourceConflict:
    """A destination that would become the copy of something else."""

    destination: EndSlug
    syncs: tuple[SyncSlug, ...]
    locked: tuple[str, ...]
    """The names of the sources that the lock has."""


@dataclass(frozen=True)
class LockUpdate:
    """What the lock becomes, and what keeps the rest from it."""

    lock: Lock
    changes: tuple[LockChange, ...] = ()
    places: tuple[PlaceConflict, ...] = ()
    services: tuple[ServiceLook, ...] = ()
    """What is on services and cannot be recorded as it is, by sync."""
    sources: tuple[SourceConflict, ...] = ()

    @property
    def has_conflicts(self) -> bool:
        """Return whether something is left that a person has to handle."""
        return bool(self.places or self.services or self.sources)


def update(
    config: Config,
    lock: Lock,
    looks: Sequence[VolumeLook],
    scope: Scope,
    services: Sequence[ServiceLook] = (),
) -> LockUpdate:
    """
    Return *lock* with what was found on drives and services, without the conflicts.

    What *scope* names is accepted as it is, unless it is a mistake in the config. What
    is on a drive that is away keeps its entry.
    """
    result = LockUpdate(lock)
    for look in looks:
        for place in look.places:
            result = _with_place(result, look, place, scope)
            is_refused = bool(result.places) and result.places[-1].look is place
            # The folders of another drive are not those of this one.
            if place.is_volume and is_refused:
                break
    for found in tell_all(services, config, lock):
        result = _with_service(result, found, scope)
    # What a mistake in the config copies there is not one of its sources.
    refused = {look.end for look in result.services}
    destinations = {
        *scope.endpoints,
        *(destination_end(sync, config) for sync in scope.service_syncs),
    }
    for slug, current in sources_of(config, result.lock).items():
        if slug in destinations - refused and result.lock.end(slug) is not None:
            result = _with_sources(result, slug, current, scope)
    return result


def _with_service(result: LockUpdate, look: ServiceLook, scope: Scope) -> LockUpdate:
    found_id, locked_id = look.found.found_id, _id_of(result.lock, look)
    is_named = look.sync_slug in scope.named_syncs
    match look.found.status:
        case _ if look.is_mistake or found_id is None:
            return replace(result, services=(*result.services, look))
        # Another sync that shares the folder may have been first.
        case _ if locked_id == found_id:
            return result
        case PlaceStatus.NOT_LOCKED:
            kind = ChangeKind.ADDED
        case PlaceStatus.ANOTHER if is_named:
            kind = ChangeKind.ACCEPTED
        case _:
            return replace(result, services=(*result.services, look))
    return replace(
        result,
        lock=_with_id(result.lock, look),
        changes=(*result.changes, LockChange(kind, look.end)),
    )


def _id_of(lock: Lock, look: ServiceLook) -> UUID | RepositoryId | None:
    """Return what *lock* has to compare with what *look* found."""
    match look:
        case RepositoryLook(end=end):
            repository = lock.repositories.get(end)
            return repository.repository_id if repository is not None else None
        case FolderLook(folder=folder):
            place = lock.end(folder)
            return place.id if place is not None else None


def _with_id(lock: Lock, look: ServiceLook) -> Lock:
    match look:
        case RepositoryLook(end=end, found=found) if found.found_id is not None:
            # Two services can have one repository, which is then one place.
            known = (
                repository.id
                for slug, repository in lock.repositories.items()
                # Another one under the same name is still meant to be the same copy.
                if repository.repository_id == found.found_id or slug == end
            )
            return lock.with_repository(
                end,
                next(known, None) or uuid4(),
                found.found_id,
            )
        case FolderLook(folder=folder, found=found) if found.found_id is not None:
            return lock.with_end(folder, found.found_id)
        case _:
            return lock


def _with_place(
    result: LockUpdate,
    look: VolumeLook,
    place: PlaceLook,
    scope: Scope,
) -> LockUpdate:
    names: Collection[str] = (
        scope.named_volumes if place.is_volume else scope.named_endpoints
    )
    found_id = place.found.found_id
    match place.found.status:
        case PlaceStatus.LOCKED:
            return result
        case PlaceStatus.NOT_LOCKED if found_id is not None:
            kind = ChangeKind.ADDED
        case PlaceStatus.ANOTHER if found_id is not None and place.name in names:
            kind = ChangeKind.ACCEPTED
        case _:
            conflict = PlaceConflict(look.volume_slug, look.path, place)
            return replace(result, places=(*result.places, conflict))
    return replace(
        result,
        lock=(
            result.lock.with_volume(VolumeSlug(place.name), found_id)
            if place.is_volume
            else result.lock.with_end(SyncEndpointSlug(place.name), found_id)
        ),
        changes=(*result.changes, LockChange(kind, place.name, place.is_volume)),
    )


def _with_sources(
    result: LockUpdate,
    slug: EndSlug,
    current: ConfigSources,
    scope: Scope,
) -> LockUpdate:
    lock = result.lock
    place = lock.end(slug)
    locked = place.sources if place is not None else ()
    match compare_sources(locked, current.ids, has_unknown=current.has_unknown):
        case SourcesStatus.SAME | SourcesStatus.LEFT_OVER:
            return result
        case SourcesStatus.MORE:
            kind, sources = ChangeKind.SOURCES_ADDED, current.ids | set(locked)
        case SourcesStatus.REPLACED if scope.named_syncs.intersection(current.syncs):
            kind, sources = ChangeKind.SOURCES_ACCEPTED, current.ids
        case SourcesStatus.REPLACED:
            names = tuple(source_names(lock, locked))
            conflict = SourceConflict(slug, current.syncs, names)
            return replace(result, sources=(*result.sources, conflict))
    names = tuple(source_names(lock, sorted(current.ids - set(locked))))
    change = LockChange(kind, slug, sources=names)
    return replace(
        result,
        lock=lock.with_sources(slug, sources),
        changes=(*result.changes, change),
    )


def source_names(lock: Lock, ids: Collection[UUID]) -> Iterator[str]:
    """Yield the names that *lock* has for *ids*, or the id of one that has none."""
    names = {
        **{place.id: str(folder) for folder, place in lock.cloud_folders.items()},
        **{place.id: str(slug) for slug, place in lock.sync_endpoints.items()},
    }
    for place_id in ids:
        yield names.get(place_id, str(place_id))


@dataclass(frozen=True)
class Forgotten:
    """What a new lock no longer has of the former one, or has otherwise."""

    gone: tuple[str, ...]
    changed: tuple[str, ...]


def forgotten(before: Lock, after: Lock) -> Forgotten:
    """Return what differs for the entries that *before* has."""
    pairs = [
        *((s, p, after.volumes.get(s)) for s, p in before.volumes.items()),
        *(
            (s, p, after.sync_endpoints.get(s))
            for s, p in before.sync_endpoints.items()
        ),
        *((str(f), p, after.end(f)) for f, p in before.cloud_folders.items()),
    ]
    repositories = [
        (str(r), (p.repository_id, p.sources), after.repositories.get(r))
        for r, p in before.repositories.items()
    ]
    return Forgotten(
        gone=tuple(
            str(slug) for slug, _, now in [*pairs, *repositories] if now is None
        ),
        changed=(
            *(str(slug) for slug, was, now in pairs if now is not None and now != was),
            # Its own id is made up again each time.
            *(
                slug
                for slug, was, now in repositories
                if now is not None and (now.repository_id, now.sources) != was
            ),
        ),
    )
