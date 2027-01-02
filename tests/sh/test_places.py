"""Tests for the ids that a generated script looks for."""

import subprocess
from datetime import UTC, datetime

import pytest

from nbkp.config import SyncEndpointSlug, SyncSlug, VolumeSlug
from nbkp.lockfile import Lock
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.sentinel import id_line
from nbkp.sh import ScriptOptions, generate_script, syncs_left_out
from nbkp.sync.testkit.seed import seed_lock
from tests.nas import nas_config

_CONFIG = nas_config(syncs=("photos", "music"))
_KNOWN = seed_lock(_CONFIG)


def _preflight(lock: Lock, sync: str) -> str:
    """Return the function of the script that checks *sync*."""
    script = generate_script(
        _CONFIG,
        ScriptOptions(platform="linux", config_path="c.yaml"),
        now=datetime(2026, 1, 1, tzinfo=UTC),
        resolved_endpoints=resolve_all_endpoints(_CONFIG),
        lock=lock,
    )
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)
    start = script.index(f"sync_{sync}_preflight() {{")
    return script[start : script.index("\n}\n", start)]


def test_a_script_looks_for_the_id_of_each_place() -> None:
    preflight = _preflight(_KNOWN, "photos")

    for place in (
        *_KNOWN.volumes.values(),
        _KNOWN.sync_endpoints[SyncEndpointSlug("photos-src")],
        _KNOWN.sync_endpoints[SyncEndpointSlug("photos-dst")],
    ):
        assert id_line(place.id) in preflight
    assert syncs_left_out(_CONFIG, _KNOWN) == ()


def test_a_folder_that_is_not_in_the_lock_blocks_its_sync_alone() -> None:
    lock = _KNOWN.without([], [SyncEndpointSlug("photos-src")])

    assert syncs_left_out(_CONFIG, lock) == ("photos",)
    assert "nbkp.lock had no id for the source" in _preflight(lock, "photos")
    assert "nbkp.lock had no id" not in _preflight(lock, "music")


def test_a_drive_that_is_not_in_the_lock_blocks_all_its_syncs() -> None:
    lock = _KNOWN.without([VolumeSlug("backup")], [])

    assert syncs_left_out(_CONFIG, lock) == ("photos", "music")


def test_a_copy_of_something_else_is_blocked() -> None:
    photos = SyncEndpointSlug("photos-dst")
    music = _KNOWN.sync_endpoints[SyncEndpointSlug("music-src")].id
    lock = _KNOWN.with_sources(photos, [music])

    assert syncs_left_out(_CONFIG, lock) == ("photos",)
    assert "nbkp.lock had other sources" in _preflight(lock, "photos")


@pytest.mark.parametrize("lock", [Lock(), _KNOWN], ids=["empty", "full"])
def test_a_disabled_sync_is_never_left_out(lock: Lock) -> None:
    photos = _CONFIG.syncs[SyncSlug("photos")]
    disabled = photos.model_copy(update={"enabled": False})
    config = _CONFIG.model_copy(update={"syncs": {"photos": disabled}})

    assert syncs_left_out(config, lock) == ()
