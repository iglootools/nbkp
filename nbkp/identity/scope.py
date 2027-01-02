"""What a command is about: what its options name, or all of the config."""

from collections.abc import Collection
from dataclasses import dataclass

from nbkp.config import (
    BaseSyncConfig,
    Config,
    RcloneSyncConfig,
    RepositorySyncConfig,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)


@dataclass(frozen=True)
class Scope:
    """The places to look at, and which of them a person named."""

    volumes: tuple[VolumeSlug, ...]
    endpoints: frozenset[SyncEndpointSlug]
    syncs: tuple[BaseSyncConfig, ...]
    """Those whose needs count: the enabled ones, and those that were named."""
    cloud_syncs: tuple[RcloneSyncConfig, ...]
    """Those whose cloud folder to look at."""
    repository_syncs: tuple[RepositorySyncConfig, ...] = ()
    """Those whose repository to look at."""
    named_volumes: frozenset[VolumeSlug] = frozenset()
    named_endpoints: frozenset[SyncEndpointSlug] = frozenset()
    """Those of the named syncs, and those on the named volumes."""
    synced_endpoints: frozenset[SyncEndpointSlug] = frozenset()
    """Those of the named syncs."""
    named_syncs: frozenset[SyncSlug] = frozenset()

    @property
    def service_syncs(self) -> tuple[RcloneSyncConfig | RepositorySyncConfig, ...]:
        """Return those that use a place on a service that has an id."""
        return (*self.cloud_syncs, *self.repository_syncs)


def scope_of(
    config: Config,
    volumes: Collection[VolumeSlug] = (),
    syncs: Collection[SyncSlug] = (),
) -> Scope:
    """
    Return what to look at for *volumes* and *syncs*, or everything without them.

    A volume comes with the folders on it that the enabled syncs use. A sync comes with
    its source and its destination, and with the volumes that they are on.
    """
    needed = [s for s in config.syncs.values() if s.enabled or s.slug in syncs]
    used = {e.slug: e.volume for sync in needed for e in config.endpoints_of(sync)}
    cloud_syncs, repository_syncs = _cloud_syncs(needed, config), _repository(needed)
    if not volumes and not syncs:
        return Scope(
            volumes=tuple(config.volumes),
            endpoints=frozenset(used),
            syncs=tuple(needed),
            cloud_syncs=cloud_syncs,
            repository_syncs=repository_syncs,
        )
    chosen = config.with_in_place_snapshots_of(list(syncs))
    of_syncs = {e.slug for s in chosen for e in config.endpoints_of(config.syncs[s])}
    of_volumes = {slug for slug, volume in used.items() if volume in volumes}
    endpoints = frozenset(of_syncs | of_volumes)
    on = {config.sync_endpoints[slug].volume for slug in endpoints}
    return Scope(
        volumes=tuple(v for v in config.volumes if v in on or v in volumes),
        endpoints=endpoints,
        syncs=tuple(needed),
        cloud_syncs=tuple(s for s in cloud_syncs if s.slug in syncs),
        repository_syncs=tuple(s for s in repository_syncs if s.slug in syncs),
        named_volumes=frozenset(volumes),
        named_endpoints=endpoints,
        synced_endpoints=frozenset(of_syncs),
        named_syncs=frozenset(syncs),
    )


def scope_of_run(config: Config, syncs: Collection[SyncSlug] | None) -> Scope:
    """
    Return what a run of *syncs* uses, or of all of them for ``None``.

    Nothing in it is named, as a run accepts no conflict.
    """
    running = [
        sync
        for slug, sync in config.syncs.items()
        if sync.enabled and (syncs is None or slug in syncs)
    ]
    used = {e.slug: e.volume for sync in running for e in config.endpoints_of(sync)}
    return Scope(
        volumes=tuple(v for v in config.volumes if v in used.values()),
        endpoints=frozenset(used),
        syncs=tuple(running),
        cloud_syncs=_cloud_syncs(running, config),
        repository_syncs=_repository(running),
    )


def _repository(
    syncs: Collection[BaseSyncConfig],
) -> tuple[RepositorySyncConfig, ...]:
    return tuple(sync for sync in syncs if isinstance(sync, RepositorySyncConfig))


def _cloud_syncs(
    syncs: Collection[BaseSyncConfig],
    config: Config,
) -> tuple[RcloneSyncConfig, ...]:
    """Return those with a cloud folder, first those that may have to create it."""
    return tuple(
        sorted(
            (sync for sync in syncs if isinstance(sync, RcloneSyncConfig)),
            key=lambda sync: config.source_slug(sync) is None,
        ),
    )
