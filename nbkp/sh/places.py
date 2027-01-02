"""Which places a script may use: those that ``nbkp.lock`` has when it is generated."""

from dataclasses import dataclass
from uuid import UUID

from nbkp.config import Config, SyncConfig, SyncEndpointSlug, SyncSlug, VolumeSlug
from nbkp.identity.lock_update import update
from nbkp.identity.scope import scope_of_run
from nbkp.lockfile import CloudFolder, Lock, Repository


@dataclass(frozen=True)
class KnownPlaces:
    """The ids to look for, and the destinations that no sync may write to."""

    lock: Lock
    refused: frozenset[SyncEndpointSlug] = frozenset()
    """Those that would become the copy of something else."""

    def volume_id(self, slug: VolumeSlug) -> UUID | None:
        """Return the id of the volume *slug*, ``None`` when it has none."""
        place = self.lock.volumes.get(slug)
        return place.id if place is not None else None

    def endpoint_id(self, slug: SyncEndpointSlug) -> UUID | None:
        """Return the id of the sync endpoint *slug*, ``None`` when it has none."""
        place = self.lock.sync_endpoints.get(slug)
        return place.id if place is not None else None


def known_places(config: Config, lock: Lock) -> KnownPlaces:
    """Return what *lock* has to say to the enabled syncs of *config*."""
    conflicts = update(config, lock, [], scope_of_run(config, None)).sources
    return KnownPlaces(
        lock,
        frozenset(
            c.destination
            for c in conflicts
            if not isinstance(c.destination, CloudFolder | Repository)
        ),
    )


def syncs_left_out(config: Config, lock: Lock) -> tuple[SyncSlug, ...]:
    """
    Return the enabled syncs that a script generated with *lock* never runs.

    A script cannot tell which drive is the right one without its id.
    """
    places = known_places(config, lock)
    return tuple(
        slug
        for slug, sync in config.syncs.items()
        if sync.enabled and not _is_known(sync, config, places)
    )


def _is_known(sync: SyncConfig, config: Config, places: KnownPlaces) -> bool:
    return all(
        endpoint.slug not in places.refused
        and places.endpoint_id(endpoint.slug) is not None
        and places.volume_id(endpoint.volume) is not None
        for endpoint in config.endpoints_of(sync)
    )
