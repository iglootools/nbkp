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


def build_adjacency(config: Config) -> tuple[dict[str, list[SyncConfig]], set[str]]:
    """
    Return the children of each node of the graph of *config*, and its roots.

    A node is a sync endpoint, a service, or the outside end of a sync that has only one
    (see :func:`source_node`). ``children`` maps a node to the syncs that start from it;
    ``roots`` is the set of nodes that start a tree: no sync writes them, or they are a
    service, which passes nothing on from one sync to another.
    """
    syncs = config.syncs.values()
    sources = dict.fromkeys(source_node(sync) for sync in syncs)
    written = {config.destination_slug(sync) for sync in syncs}
    children = {
        source: [sync for sync in syncs if source_node(sync) == source]
        for source in sources
    }
    return children, {source for source in sources if source not in written}
