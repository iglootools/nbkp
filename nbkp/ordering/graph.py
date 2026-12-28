"""Ordering syncs by their dependencies, and the endpoint graph they form."""

from collections.abc import Mapping
from graphlib import TopologicalSorter

from nbkp.config import SyncConfig, SyncSlug, sync_predecessors


def sort_syncs(syncs: Mapping[SyncSlug, SyncConfig]) -> list[SyncSlug]:
    """
    Slugs in dependency order, upstream first.

    ``Config`` validation rejects dependency cycles, so the ``CycleError``
    ``static_order`` raises on one would mean a bug, not a config error.
    """
    return list(TopologicalSorter(sync_predecessors(syncs)).static_order())


def source_node(sync: SyncConfig) -> str:
    """
    Return the graph node *sync* starts from: its source, or the sync itself.

    A sync without a source reads from outside nbkp's volumes. A slug has no dot, so
    ``command.<slug>`` is never an endpoint's.
    """
    return sync.source if sync.source is not None else f"{sync.type}.{sync.slug}"


def destination_node(sync: SyncConfig) -> str:
    """Return the graph node *sync* ends at, as :func:`source_node` for its source."""
    return (
        sync.destination if sync.destination is not None else f"{sync.type}.{sync.slug}"
    )


def build_adjacency(
    syncs: Mapping[SyncSlug, SyncConfig],
) -> tuple[dict[str, list[SyncConfig]], set[str]]:
    """
    Return the children of each node of the graph, and its roots.

    A node is a sync endpoint, or the outside end of a sync that has only one (see
    :func:`source_node`). ``children`` maps a node to the syncs that start from it;
    ``roots`` is the set of nodes no sync ends at.
    """
    all_sources = {source_node(sync) for sync in syncs.values()}
    all_destinations = {destination_node(sync) for sync in syncs.values()}
    children = {
        source: [sync for sync in syncs.values() if source_node(sync) == source]
        for source in dict.fromkeys(source_node(sync) for sync in syncs.values())
    }
    return children, all_sources - all_destinations
