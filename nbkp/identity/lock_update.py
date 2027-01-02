"""
What becomes of ``nbkp.lock``, from what was found on the drives and the config.

Only ids and sources decide: never what the files of a folder are.
"""

from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum, auto
from uuid import UUID, uuid4

from nbkp.config import (
    CloudFolder,
    Commands,
    Config,
    EndSlug,
    GitServer,
    RcloneSyncConfig,
    Repository,
    RepositoryService,
    ServiceSource,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)
from nbkp.identity.cloud import FolderLook
from nbkp.identity.look import PlaceLook, VolumeLook
from nbkp.identity.places import PlaceStatus
from nbkp.identity.scope import Scope
from nbkp.identity.services import (
    AddressLook,
    RepositoryLook,
    ServiceLook,
    tell_all,
)
from nbkp.lockfile import Lock, RepositoryId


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
        destination, ends = config.destination_end(sync), config.source_ends(sync)
        if destination is None:
            continue
        before = sources.get(destination, ConfigSources())
        places = [lock.end(end) for end in ends]
        sources[destination] = ConfigSources(
            (*before.syncs, sync.slug),
            before.ids | {place.id for place in places if place is not None},
            before.has_unknown or not places or None in places,
        )
    return sources


@dataclass(frozen=True)
class Leftovers:
    """What the lock has, and the config does not."""

    volumes: tuple[VolumeSlug, ...] = ()
    endpoints: tuple[SyncEndpointSlug, ...] = ()
    folders: tuple[CloudFolder, ...] = ()
    services: tuple[Repository | ServiceSource, ...] = ()
    git_servers: tuple[GitServer, ...] = ()
    sources: Mapping[EndSlug, tuple[UUID, ...]] = field(default_factory=dict)
    """By destination, those that no sync copies there any more."""

    def __bool__(self) -> bool:
        """Return whether there is anything."""
        return any(
            (
                self.volumes,
                self.endpoints,
                self.folders,
                self.services,
                self.git_servers,
                self.sources,
            ),
        )


def leftovers(config: Config, lock: Lock) -> Leftovers:
    """Return what *lock* has and *config* does not, which needs no drive to tell."""
    used = {
        config.cloud_folder(sync)
        for sync in config.syncs.values()
        if isinstance(sync, RcloneSyncConfig)
    }
    return Leftovers(
        volumes=tuple(s for s in lock.volumes if s not in config.volumes),
        endpoints=tuple(
            s for s in lock.sync_endpoints if s not in config.sync_endpoints
        ),
        folders=tuple(f for f in lock.cloud_folders if f not in used),
        services=(
            *(
                repository
                for repository in lock.repositories
                if not isinstance(
                    config.services.get(repository.service),
                    RepositoryService,
                )
            ),
            *(
                source
                for source in lock.service_sources
                if (service := config.services.get(source.service)) is None
                or service.server is None
            ),
        ),
        git_servers=tuple(
            server
            for host in lock.git_servers
            if (server := GitServer(host)) not in _git_servers(config)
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


def _git_servers(config: Config) -> set[EndSlug]:
    return {end for sync in config.syncs.values() for end in config.source_ends(sync)}


def prune(lock: Lock, left: Leftovers) -> Lock:
    """Return *lock* without what is *left* over."""
    for slug, gone in left.sources.items():
        place = lock.end(slug)
        kept = [i for i in place.sources if i not in gone] if place is not None else []
        lock = lock.with_sources(slug, kept)
    return lock.without(
        left.volumes,
        [*left.endpoints, *left.folders, *left.services, *left.git_servers],
    )


class ChangeKind(StrEnum):
    """What becomes of an entry of the lock."""

    ADDED = auto()
    ACCEPTED = auto()
    """It gets another id, as a person named it."""
    MOVED = auto()
    """It gets another address, and keeps its id, as a person named it."""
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
    reversed_from: tuple[str, ...] = ()
    """The names of the new sources that are themselves copies of it."""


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
    *,
    answered: Collection[SyncSlug] = (),
) -> LockUpdate:
    """
    Return *lock* with what was found on drives and services, without the conflicts.

    What *scope* names is accepted as it is, unless it is a mistake in the config. What
    is on a drive that is away keeps its entry. The git server of a sync is only
    recorded once it *answered*, as its address may be wrong.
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
        *(config.destination_end(sync) for sync in scope.service_syncs),
    }
    unnamed = [
        end
        for sync in scope.syncs
        if config.destination_end(sync) in destinations - refused
        for end in config.source_ends(sync)
        if isinstance(end, Commands)
        or (isinstance(end, GitServer) and sync.slug in answered)
    ]
    result = replace(result, lock=_with_unnamed(result.lock, unnamed))
    for slug, current in sources_of(config, result.lock).items():
        if slug in destinations - refused and result.lock.end(slug) is not None:
            result = _with_sources(result, slug, current, config, scope)
    return result


def _with_unnamed(lock: Lock, ends: Collection[GitServer | Commands]) -> Lock:
    """Return *lock* with an id for each of *ends*, which its destination then shows."""
    for end in ends:
        if lock.end(end) is None:
            lock = lock.with_end(end, uuid4())
    return lock


def _with_address(result: LockUpdate, look: AddressLook, scope: Scope) -> LockUpdate:
    locked = result.lock.end(look.end)
    if locked is None:
        kind, place_id = ChangeKind.ADDED, uuid4()
    elif locked.address == look.address:
        return result
    elif look.sync_slug in scope.named_syncs or look.service in scope.named_services:
        kind, place_id = ChangeKind.MOVED, locked.id
    else:
        return replace(result, services=(*result.services, look))
    return replace(
        result,
        lock=result.lock.with_end(look.end, place_id, look.address),
        changes=(*result.changes, LockChange(kind, look.end)),
    )


def _with_service(result: LockUpdate, look: ServiceLook, scope: Scope) -> LockUpdate:
    if isinstance(look, AddressLook):
        return _with_address(result, look, scope)
    found_id, locked_id = look.found.found_id, _id_of(result.lock, look)
    is_named = look.sync_slug in scope.named_syncs or (
        # A service can have many cloud folders, but is one repository.
        isinstance(look, RepositoryLook) and look.end.service in scope.named_services
    )
    match look.found.status:
        case PlaceStatus.TWO_IDS:
            return replace(result, services=(*result.services, look))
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


def _id_of(
    lock: Lock,
    look: FolderLook | RepositoryLook,
) -> UUID | RepositoryId | None:
    """Return what *lock* has to compare with what *look* found."""
    match look:
        case RepositoryLook(end=end):
            repository = lock.repositories.get(end)
            return repository.repository_id if repository is not None else None
        case FolderLook(folder=folder):
            place = lock.end(folder)
            return place.id if place is not None else None


def _with_id(lock: Lock, look: FolderLook | RepositoryLook) -> Lock:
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
    config: Config,
    scope: Scope,
) -> LockUpdate:
    lock = result.lock
    place = lock.end(slug)
    locked = place.sources if place is not None else ()
    status = compare_sources(locked, current.ids, has_unknown=current.has_unknown)
    if status in {SourcesStatus.SAME, SourcesStatus.LEFT_OVER}:
        return result
    is_named = bool(scope.named_syncs.intersection(current.syncs))
    was_reversed = bool(copies_among(lock, slug, current.ids))
    if was_reversed and is_named:
        lock = _without_former_way(lock, slug, config)
    # Still there when the config itself has a loop, through two names of one folder.
    reversed_from = copies_among(lock, slug, current.ids)
    is_replaced = status is SourcesStatus.REPLACED
    if reversed_from or (is_replaced and not is_named):
        conflict = SourceConflict(
            slug,
            current.syncs,
            tuple(source_names(lock, locked)),
            tuple(source_names(lock, reversed_from)),
        )
        return replace(result, sources=(*result.sources, conflict))
    kind = (
        ChangeKind.SOURCES_ACCEPTED
        if is_replaced or was_reversed
        else ChangeKind.SOURCES_ADDED
    )
    names = tuple(source_names(lock, sorted(current.ids - set(locked))))
    change = LockChange(kind, slug, sources=names)
    return replace(
        result,
        lock=lock.with_sources(slug, current.ids),
        changes=(*result.changes, change),
    )


def copies_among(lock: Lock, slug: EndSlug, ids: Collection[UUID]) -> list[UUID]:
    """
    Return those of *ids* that the lock has as copies of *slug*, directly or not.

    With one of them as its source, *slug* would get an older state of itself.
    """
    place = lock.end(slug)
    if place is None:
        return []
    return sorted(i for i in ids if place.id in _all_sources(lock, i))


def _all_sources(lock: Lock, place_id: UUID) -> set[UUID]:
    """Return what the place with *place_id* is a copy of, directly or not."""
    sources = _sources_by_id(lock)
    found, left = set[UUID](), [place_id]
    while left:
        new = sources.get(left.pop(), frozenset[UUID]()) - found
        found.update(new)
        left.extend(new)
    return found


def _sources_by_id(lock: Lock) -> dict[UUID, frozenset[UUID]]:
    sources: dict[UUID, frozenset[UUID]] = {}
    for place in lock.ends.values():
        # Two names can have one folder, and so one id.
        before = sources.get(place.id, frozenset[UUID]())
        sources[place.id] = before.union(place.sources)
    return sources


def _without_former_way(lock: Lock, slug: EndSlug, config: Config) -> Lock:
    """Return *lock* without what made others a copy of *slug*, and no sync does now."""
    place = lock.end(slug)
    if place is None:
        return lock
    current = sources_of(config, lock)
    after = {
        place.id,
        *(p.id for p in lock.ends.values() if place.id in _all_sources(lock, p.id)),
    }
    for end, copy in lock.ends.items():
        known = current.get(end, ConfigSources()).ids
        kept = [i for i in copy.sources if i in known or i not in after]
        if end != slug and len(kept) < len(copy.sources):
            lock = lock.with_sources(end, kept)
    return lock


def source_names(lock: Lock, ids: Collection[UUID]) -> Iterator[str]:
    """Yield the names that *lock* has for *ids*, or the id of one that has none."""
    names = {place.id: str(end) for end, place in lock.ends.items()}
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
        *((str(s), p, after.end(s)) for s, p in before.service_sources.items()),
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
