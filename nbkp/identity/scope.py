"""What a command is about: what its options name, or all of the config."""

from collections.abc import Collection
from dataclasses import dataclass

from nbkp.config import (
    BaseSyncConfig,
    Config,
    GitSyncConfig,
    RcloneService,
    RcloneSyncConfig,
    ServiceSlug,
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
    service_syncs: tuple[BaseSyncConfig, ...] = ()
    """Those whose service to ask, with these."""
    named_volumes: frozenset[VolumeSlug] = frozenset()
    named_endpoints: frozenset[SyncEndpointSlug] = frozenset()
    """Those of the named syncs, and those on the named volumes."""
    synced_endpoints: frozenset[SyncEndpointSlug] = frozenset()
    """Those of the named syncs."""
    named_syncs: frozenset[SyncSlug] = frozenset()
    named_services: frozenset[ServiceSlug] = frozenset()


def scope_of(
    config: Config,
    volumes: Collection[VolumeSlug] = (),
    syncs: Collection[SyncSlug] = (),
    services: Collection[ServiceSlug] = (),
) -> Scope:
    """
    Return what to look at for the places given, or everything without them.

    A volume comes with the folders on it that the enabled syncs use. A sync comes with
    its source and its destination, and with the volumes that they are on. A service
    comes alone.
    """
    needed = [s for s in config.syncs.values() if s.enabled or s.slug in syncs]
    used = {e.slug: e.volume for sync in needed for e in config.endpoints_of(sync)}
    cloud_syncs = _cloud_syncs(needed, config)
    service_syncs = _service_syncs(needed, config)
    if not (volumes or syncs or services):
        return Scope(
            volumes=tuple(config.volumes),
            endpoints=frozenset(used),
            syncs=tuple(needed),
            cloud_syncs=cloud_syncs,
            service_syncs=service_syncs,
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
        service_syncs=tuple(
            sync
            for sync in service_syncs
            if sync.slug in syncs or config.service_slug(sync) in services
        ),
        named_volumes=frozenset(volumes),
        named_endpoints=endpoints,
        synced_endpoints=frozenset(of_syncs),
        named_syncs=frozenset(syncs),
        named_services=frozenset(services),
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
        service_syncs=_service_syncs(running, config),
    )


def _service_syncs(
    syncs: Collection[BaseSyncConfig],
    config: Config,
) -> tuple[BaseSyncConfig, ...]:
    """Return those that use something outside the volumes that has an id."""
    cloud = _cloud_syncs(syncs, config)
    return (
        *cloud,
        *(
            sync
            for sync in syncs
            if sync not in cloud
            and (
                config.service_slug(sync) is not None
                or (isinstance(sync, GitSyncConfig) and sync.urls)
            )
        ),
    )


def _cloud_syncs(
    syncs: Collection[BaseSyncConfig],
    config: Config,
) -> tuple[RcloneSyncConfig, ...]:
    """Return those whose cloud folder has a sentinel, first those that write there."""
    return tuple(
        sorted(
            (
                sync
                for sync in syncs
                if isinstance(sync, RcloneSyncConfig)
                and not config.service_of(sync, RcloneService).read_only
            ),
            key=lambda sync: config.source_slug(sync) is None,
        ),
    )
