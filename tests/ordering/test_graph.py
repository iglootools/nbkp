from graphlib import CycleError

import pytest

from nbkp.config import Config, RsyncSyncConfig, SyncSlug
from nbkp.ordering.graph import sort_syncs


def _sync(
    slug: str,
    src_ep: str,
    dst_ep: str,
) -> RsyncSyncConfig:
    return RsyncSyncConfig(
        slug=slug,
        source=src_ep,
        destination=dst_ep,
    )


class TestSortSyncs:
    def test_independent_syncs(self) -> None:
        syncs = {
            SyncSlug("a"): _sync("a", "ep-v1", "ep-v2"),
            SyncSlug("b"): _sync("b", "ep-v3", "ep-v4"),
        }
        result = sort_syncs(Config(), syncs)
        assert set(result) == {"a", "b"}

    def test_upstream_downstream_syncs_sorted(self) -> None:
        syncs = {
            SyncSlug("b"): _sync("b", "ep-usb", "ep-nas"),
            SyncSlug("a"): _sync("a", "ep-laptop", "ep-usb"),
        }
        result = sort_syncs(Config(), syncs)
        assert result.index(SyncSlug("a")) < result.index(SyncSlug("b"))

    def test_no_dependency_different_endpoints(self) -> None:
        syncs = {
            SyncSlug("a"): _sync("a", "ep-laptop", "ep-usb-photos"),
            SyncSlug("b"): _sync("b", "ep-usb-music", "ep-nas"),
        }
        result = sort_syncs(Config(), syncs)
        assert set(result) == {"a", "b"}

    def test_chain_dependency(self) -> None:
        syncs = {
            SyncSlug("c"): _sync("c", "ep-v2", "ep-v3"),
            SyncSlug("a"): _sync("a", "ep-v0", "ep-v1"),
            SyncSlug("b"): _sync("b", "ep-v1", "ep-v2"),
        }
        result = sort_syncs(Config(), syncs)
        assert result.index(SyncSlug("a")) < result.index(SyncSlug("b"))
        assert result.index(SyncSlug("b")) < result.index(SyncSlug("c"))

    def test_cycle_raises(self) -> None:
        # a writes to ep-v1, b reads from ep-v1 and writes to ep-v2,
        # a reads from ep-v2 → cycle
        syncs = {
            SyncSlug("a"): _sync("a", "ep-v2", "ep-v1"),
            SyncSlug("b"): _sync("b", "ep-v1", "ep-v2"),
        }
        with pytest.raises(CycleError):
            sort_syncs(Config(), syncs)

    def test_empty_syncs(self) -> None:
        assert sort_syncs(Config(), {}) == []

    def test_single_sync(self) -> None:
        syncs = {SyncSlug("a"): _sync("a", "ep-v1", "ep-v2")}
        assert sort_syncs(Config(), syncs) == ["a"]

    def test_self_loop_ignored(self) -> None:
        # a reads and writes to same endpoint — not a cycle
        syncs = {
            SyncSlug("a"): _sync("a", "ep-v1", "ep-v1"),
        }
        assert sort_syncs(Config(), syncs) == ["a"]
