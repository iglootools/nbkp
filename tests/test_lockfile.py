"""Tests for `nbkp.lock`, the file with the ids of the drives and folders."""

from pathlib import Path
from uuid import UUID

import pytest

from nbkp.config import (
    CloudFolder,
    PlaceSlug,
    Repository,
    ServiceSlug,
    SyncEndpointSlug,
    VolumeSlug,
)
from nbkp.lockfile import (
    Lock,
    LockedPlace,
    LockFileError,
    LockFileErrorKind,
    read_lock_file,
    write_lock_file,
)

_A, _B = (UUID(int=n, version=4) for n in (1, 2))
_FOLDER = CloudFolder(ServiceSlug("cloud"), "backup/media")
_VAULT = Repository(ServiceSlug("vault"))
_LOCK = (
    Lock()
    .with_volume(VolumeSlug("usb"), _A)
    .with_end(SyncEndpointSlug("photos"), _B)
    .with_end(_FOLDER, _A)
    .with_repository(_VAULT, _B, "0" * 64)
)


def test_what_is_written_is_read_back(tmp_path: Path) -> None:
    path = tmp_path / "nbkp.lock"

    write_lock_file(path, _LOCK)

    assert read_lock_file(path) == _LOCK
    lines = [line for line in path.read_text().splitlines() if line[0] not in "# "]
    assert lines == ["version: 1", "volumes:", "sync-endpoints:", "services:"]
    assert list(tmp_path.iterdir()) == [path]


def test_no_file_is_an_empty_lock(tmp_path: Path) -> None:
    assert read_lock_file(tmp_path / "nbkp.lock") == Lock()


def test_a_link_stays_a_link(tmp_path: Path) -> None:
    target = tmp_path / "dotfiles/nbkp.lock"
    target.parent.mkdir()
    path = tmp_path / "nbkp.lock"
    path.symlink_to(target)

    write_lock_file(path, _LOCK)

    assert path.is_symlink()
    assert read_lock_file(target) == _LOCK


@pytest.mark.parametrize(
    "text",
    [
        "version: 2",
        "volumes: {usb: {id: 7}}",
        "services: {vault: {id: 90af9a3fe7}}",
        f"services: {{vault: {{id: {_A}, repository-id: 90af9a3fe7}}}}",
        "volumes: [",
        # What a later version may add, and this one would lose.
        "version: 1\nmore: {}",
    ],
)
def test_a_file_that_is_not_understood_is_refused(tmp_path: Path, text: str) -> None:
    path = tmp_path / "nbkp.lock"
    path.write_text(text)

    with pytest.raises(LockFileError) as raised:
        read_lock_file(path)

    assert raised.value.kind is LockFileErrorKind.INVALID


def test_a_file_that_cannot_be_read_or_written_says_so(tmp_path: Path) -> None:
    with pytest.raises(LockFileError) as raised:
        read_lock_file(tmp_path)
    assert raised.value.kind is LockFileErrorKind.UNREADABLE

    with pytest.raises(LockFileError) as raised:
        write_lock_file(tmp_path / "missing/nbkp.lock", _LOCK)
    assert raised.value.kind is LockFileErrorKind.UNWRITABLE


@pytest.mark.parametrize("end", [SyncEndpointSlug("photos"), _FOLDER])
def test_sources_are_kept_in_order_and_outlive_another_id(end: PlaceSlug) -> None:
    lock = _LOCK.with_sources(end, [_B, _A]).with_end(end, _A)

    assert lock.end(end) == LockedPlace(id=_A, sources=(_A, _B))


def test_entries_are_left_out_by_name() -> None:
    kept = _LOCK.without(
        [VolumeSlug("usb")],
        [SyncEndpointSlug("docs"), _FOLDER, _VAULT],
    )

    assert not kept.volumes
    assert set(kept.sync_endpoints) == {"photos"}
    assert not kept.services
