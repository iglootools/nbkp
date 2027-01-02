"""Tests for what becomes of the lock, without any drive."""

from uuid import UUID

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    ResticService,
    ResticSyncConfig,
    RsyncSyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    VolumeSlug,
)
from nbkp.identity.lock_update import (
    ChangeKind,
    LockUpdate,
    SourcesStatus,
    compare_sources,
    forgotten,
    leftovers,
    prune,
    update,
)
from nbkp.identity.scope import scope_of
from nbkp.lockfile import Lock

_A, _B, _C, _D = (UUID(int=n, version=4) for n in (1, 2, 3, 4))
_PHOTOS, _MUSIC, _COPY = (SyncEndpointSlug(s) for s in ("photos", "music", "copy"))
_USB = VolumeSlug("usb")


def _config(source: str = "photos", *, enabled: bool = True) -> Config:
    """Return one of two folders copied to a third one."""
    sync = RsyncSyncConfig(
        slug="s",
        source=source,
        destination="copy",
        enabled=enabled,
    )
    return Config(
        volumes={"usb": LocalVolume(slug="usb", path="/usb")},
        sync_endpoints={
            slug: SyncEndpoint(slug=slug, volume="usb", subdir=slug)
            for slug in ("photos", "music", "copy")
        },
        syncs={"s": sync},
    )


def _chain(*ways: tuple[str, str]) -> Config:
    """Return the folders of :func:`_config`, with a sync for each of *ways*."""
    syncs = {
        f"s{i}": RsyncSyncConfig(slug=f"s{i}", source=source, destination=destination)
        for i, (source, destination) in enumerate(ways)
    }
    return _config().model_copy(update={"syncs": syncs})


_LOCK = (
    Lock()
    .with_volume(_USB, _D)
    .with_end(_PHOTOS, _A)
    .with_end(_MUSIC, _B)
    .with_end(_COPY, _C)
)


@pytest.mark.parametrize(
    ("locked", "current", "has_unknown", "expected"),
    [
        ({_A, _B}, {_A, _B}, False, SourcesStatus.SAME),
        (set(), {_A}, False, SourcesStatus.MORE),
        ({_A}, {_A, _B}, False, SourcesStatus.MORE),
        ({_A, _B}, {_A}, False, SourcesStatus.LEFT_OVER),
        ({_A, _B}, {_A, _C}, False, SourcesStatus.REPLACED),
        ({_A}, {_B}, False, SourcesStatus.REPLACED),
        # No sync copies there any more: the folder is still what it was.
        ({_A}, set(), False, SourcesStatus.SAME),
        # The one that is not known may have taken the place of the other.
        ({_A, _B}, {_A}, True, SourcesStatus.REPLACED),
        ({_A}, set(), True, SourcesStatus.REPLACED),
        ({_A}, {_A}, True, SourcesStatus.SAME),
    ],
)
def test_compare_sources(
    locked: set[UUID],
    current: set[UUID],
    expected: SourcesStatus,
    *,
    has_unknown: bool,
) -> None:
    assert compare_sources(locked, current, has_unknown=has_unknown) is expected


def _update(config: Config, lock: Lock, *syncs: str) -> LockUpdate:
    named = tuple(SyncSlug(slug) for slug in syncs)
    return update(config, lock, [], scope_of(config, syncs=named))


def test_a_destination_gets_its_source_while_the_drives_are_away() -> None:
    done = _update(_config(), _LOCK)

    assert done.lock.sync_endpoints[_COPY].sources == (_A,)
    [change] = done.changes
    assert (change.kind, change.sources) == (ChangeKind.SOURCES_ADDED, ("photos",))


def test_a_repository_on_a_drive_is_a_copy_of_all_that_is_backed_up_there() -> None:
    service = ResticService(
        slug="history",
        type="restic",
        sync_endpoint="copy",
        credential_id="history",
    )
    syncs = {
        slug: ResticSyncConfig(slug=slug, source=slug, destination="history")
        for slug in ("photos", "music")
    }
    config = _config().model_copy(
        update={"services": {service.slug: service}, "syncs": syncs},
    )

    done = _update(config, _LOCK)

    assert done.lock.sync_endpoints[_COPY].sources == (_A, _B)
    assert not done.has_conflicts


def test_another_source_is_only_accepted_by_the_name_of_the_sync() -> None:
    lock = _LOCK.with_sources(_COPY, [_A])

    refused = _update(_config("music"), lock)

    [conflict] = refused.sources
    assert (conflict.destination, conflict.locked) == ("copy", ("photos",))
    assert refused.lock == lock

    accepted = _update(_config("music"), lock, "s")

    assert not accepted.has_conflicts
    assert accepted.lock.sync_endpoints[_COPY].sources == (_B,)


def test_a_copy_goes_back_to_its_source_only_by_the_name_of_the_sync() -> None:
    lock = _LOCK.with_sources(_COPY, [_A])
    back = _chain(("copy", "photos"))

    refused = _update(back, lock)

    [conflict] = refused.sources
    assert (conflict.destination, conflict.reversed_from) == ("photos", ("copy",))
    assert refused.lock == lock

    accepted = _update(back, lock, "s0")

    assert not accepted.has_conflicts
    [change] = accepted.changes
    assert (change.kind, change.sources) == (ChangeKind.SOURCES_ACCEPTED, ("copy",))
    # Only one way at a time, so the former one has to be accepted again too.
    assert accepted.lock == _LOCK.with_sources(_PHOTOS, [_C])
    assert _update(_config(), accepted.lock).has_conflicts
    assert _update(_config(), accepted.lock, "s").lock == lock


def test_a_copy_of_a_copy_goes_back_only_by_the_name_of_the_sync() -> None:
    """The link that stays in the config stays in the lock."""
    lock = _LOCK.with_sources(_MUSIC, [_A]).with_sources(_COPY, [_B])
    restored = _chain(("music", "copy"), ("copy", "photos"))

    [conflict] = _update(restored, lock).sources
    assert (conflict.destination, conflict.reversed_from) == ("photos", ("copy",))

    accepted = _update(restored, lock, "s1")

    assert not accepted.has_conflicts
    assert accepted.lock == _LOCK.with_sources(_COPY, [_B]).with_sources(_PHOTOS, [_C])


def test_a_relay_that_gets_what_is_copied_from_it_is_a_conflict() -> None:
    """It changes what the relay is a copy of, and the direction."""
    lock = _LOCK.with_sources(_MUSIC, [_A]).with_sources(_COPY, [_B])
    back = _chain(("copy", "music"))

    [conflict] = _update(back, lock).sources
    assert (conflict.locked, conflict.reversed_from) == (("photos",), ("copy",))
    accepted = _update(back, lock, "s0")
    assert accepted.lock == _LOCK.with_sources(_MUSIC, [_C])


def test_a_source_that_was_never_seen_does_not_replace_another_unnoticed() -> None:
    lock = _LOCK.without([], [_MUSIC]).with_sources(_COPY, [_A])

    assert _update(_config("music"), lock).has_conflicts


@pytest.mark.parametrize("config", [_config(enabled=False), _config()])
def test_a_disabled_sync_is_still_in_the_config(config: Config) -> None:
    assert not leftovers(config, _LOCK.with_sources(_COPY, [_A]))


def test_what_left_the_config_is_pruned_and_the_sources_stay() -> None:
    old, gone = VolumeSlug("old"), SyncEndpointSlug("gone")
    lock = _LOCK.with_sources(_COPY, [_A])
    left = leftovers(_config(), lock.with_volume(old, _B).with_end(gone, _B))

    assert (left.volumes, left.endpoints, dict(left.sources)) == ((old,), (gone,), {})
    assert prune(lock.with_volume(old, _B).with_end(gone, _B), left) == lock


def test_a_source_that_left_is_pruned_when_others_still_go_there() -> None:
    lock = _LOCK.with_sources(_COPY, [_A, _B])

    left = leftovers(_config(), lock)

    assert dict(left.sources) == {"copy": (_B,)}
    assert prune(lock, left) == _LOCK.with_sources(_COPY, [_A])


def test_pruning_never_makes_way_for_another_source() -> None:
    lock = _LOCK.with_sources(_COPY, [_A])

    left = leftovers(_config("music"), lock)

    assert not left
    assert _update(_config("music"), prune(lock, left)).has_conflicts


def test_a_reset_says_what_it_forgets() -> None:
    after = _LOCK.without([_USB], []).with_end(_PHOTOS, _D)

    lost = forgotten(_LOCK, after)

    assert (lost.gone, lost.changed) == (("usb",), ("photos",))
