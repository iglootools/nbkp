"""What a command is about: what its options name, or all of the config."""

from collections.abc import Collection
from dataclasses import dataclass

from nbkp.config import (
    BaseSyncConfig,
    Config,
    RcloneSyncConfig,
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
    exports: tuple[RcloneSyncConfig, ...]
    """The syncs whose folder on a service has to be marked."""
    named_volumes: frozenset[VolumeSlug] = frozenset()
    named_endpoints: frozenset[SyncEndpointSlug] = frozenset()
    """Those of the named syncs, and those on the named volumes."""
    synced_endpoints: frozenset[SyncEndpointSlug] = frozenset()
    """Those of the named syncs."""
    named_syncs: frozenset[SyncSlug] = frozenset()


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
    exports = [
        sync
        for sync in needed
        if isinstance(sync, RcloneSyncConfig) and config.source_slug(sync) is not None
    ]
    if not volumes and not syncs:
        return Scope(
            volumes=tuple(config.volumes),
            endpoints=frozenset(used),
            syncs=tuple(needed),
            exports=tuple(exports),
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
        exports=tuple(s for s in exports if s.slug in syncs),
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
        exports=(),
    )
