"""Ordering syncs by their dependencies, and the graph they form."""

from collections.abc import Mapping
from graphlib import TopologicalSorter

from nbkp.config import Config, SyncConfig, SyncSlug


def sort_syncs(config: Config, syncs: Mapping[SyncSlug, SyncConfig]) -> list[SyncSlug]:
    """
    Return the slugs of *syncs*, from *config*, in dependency order, upstream first.

    ``Config`` validation rejects dependency cycles, so the ``CycleError``
    ``static_order`` raises on one would mean a bug, not a config error.
    """
    return list(TopologicalSorter(config.sync_predecessors(syncs)).static_order())


def source_node(sync: SyncConfig) -> str:
    """
    Return the graph node *sync* starts from: its source, or the sync itself.

    A sync without a source reads what the config has no entry for. A slug has no dot,
    so ``command.<slug>`` is never that of an endpoint or a service.
    """
    return sync.source if sync.source is not None else f"{sync.type}.{sync.slug}"


def destination_node(config: Config, sync: SyncConfig) -> str:
    """
    Return the graph node *sync* ends at, as :func:`source_node` for its source.

    A repository on a volume is the sync endpoint that holds it, which others can read.
    """
    return (
        config.destination_slug(sync) or sync.destination or f"{sync.type}.{sync.slug}"
    )


def upstream_of(config: Config) -> dict[SyncSlug, SyncSlug]:
    """
    Return the sync that each one of *config* is drawn after, if it is after any.

    Several can write what it reads, in one repository or cloud folder: it is the first.
    """
    return {
        slug: next(writer for writer in config.syncs if writer in writers)
        for slug, writers in config.sync_predecessors(config.syncs).items()
        if writers
    }
