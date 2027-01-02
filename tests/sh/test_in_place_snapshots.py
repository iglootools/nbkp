"""Tests for the in-place snapshots in the script that ``nbkp sh`` generates."""

import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from nbkp.config import (
    Config,
    InPlaceSnapshotEngine,
    InPlaceSnapshotSyncConfig,
    LocalVolume,
    RsyncSyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    VolumeInPlaceSnapshotsConfig,
)
from nbkp.sh import ScriptOptions
from nbkp.sh.places import known_places
from nbkp.sh.preflight import build_preflight_block
from nbkp.sh.spec import SyncSpec, build_sync_spec
from nbkp.sh.steps import build_steps
from nbkp.sync.testkit.seed import create_seed_sentinels, seed_lock
from tests._scripts import script_of

_OPTIONS = ScriptOptions(platform="linux", config_path="/etc/nbkp")
_PLACE = "/drive/.nbkp-snapshots"


def _config(
    engine: InPlaceSnapshotEngine,
    subdir: str | None = "photos",
    root: Path = Path("/"),
) -> Config:
    return Config(
        volumes={
            "drive": LocalVolume(
                slug="drive",
                path=str(root / "drive"),
                in_place_snapshots=VolumeInPlaceSnapshotsConfig(engine=engine),
            ),
            "backup": LocalVolume(slug="backup", path=str(root / "backup")),
        },
        sync_endpoints={
            "photos": SyncEndpoint(slug="photos", volume="drive", subdir=subdir),
            "copy": SyncEndpoint(slug="copy", volume="backup"),
        },
        syncs={
            "copy": RsyncSyncConfig(slug="copy", source="photos", destination="copy"),
        },
    ).with_in_place_snapshots()


def _spec(config: Config) -> SyncSpec:
    sync = config.syncs[SyncSlug("snapshot-photos")]
    assert isinstance(sync, InPlaceSnapshotSyncConfig)
    paths = {
        slug: vol.path for slug, vol in config.volumes.items() if vol.path is not None
    }
    return build_sync_spec(
        sync,
        config,
        paths,
        {},
        "linux",
        places=known_places(config, seed_lock(config)),
    )


def _script(config: Config) -> str:
    return script_of(
        config,
        _OPTIONS,
        now=datetime(2026, 2, 21, 12, 0, 0, tzinfo=UTC),
        resolved_endpoints={},
    )


@pytest.mark.parametrize(
    ("engine", "titles", "command"),
    [
        (
            "reflink",
            [
                "Cleanup orphaned snapshots",
                "Reflink snapshot (skip if dry-run)",
                "Flush to the disk (skip if dry-run)",
                "Update latest symlink (skip if dry-run)",
            ],
            "cp -a --reflink=always /drive/photos/. ",
        ),
        (
            "btrfs",
            [
                "Btrfs snapshot (skip if dry-run)",
                "Update latest symlink (skip if dry-run)",
            ],
            "btrfs subvolume snapshot -r /drive/photos ",
        ),
        (
            "zfs",
            [
                "ZFS snapshot (skip if dry-run)",
                "Update latest symlink (skip if dry-run)",
            ],
            "zfs list -H -o name /drive/photos",
        ),
    ],
)
def test_the_source_itself_is_captured(
    engine: InPlaceSnapshotEngine,
    titles: list[str],
    command: str,
) -> None:
    steps = build_steps(_spec(_config(engine)))

    assert [step.title for step in steps] == titles
    assert any(command in step.body for step in steps)


def test_the_snapshots_of_a_whole_volume_leave_themselves_out() -> None:
    [snapshot] = [
        step
        for step in build_steps(_spec(_config("reflink", subdir=None)))
        if step.title.startswith("Reflink")
    ]

    assert "'!' -name .nbkp-snapshots" in snapshot.body


def test_preflight_checks_the_source_and_no_staging() -> None:
    block = build_preflight_block(_spec(_config("btrfs")))

    assert "stat -c %i /drive/photos" in block
    assert "test -O /drive/photos" in block
    assert "the folder holds other filesystems" in block
    assert "staging" not in block
    assert "rsync" not in block


def test_the_link_leads_to_the_dataset_of_the_source() -> None:
    block = build_preflight_block(_spec(_config("zfs")))

    assert f"readlink {_PLACE}/photos/snapshots" in block
    assert "= ../../photos/.zfs/snapshot ]" in block


def test_the_dataset_has_to_hide_its_snapshots_only_when_a_sync_writes_it() -> None:
    config = _config("zfs")
    assert '"$NBKP_DST_SNAPDIR" != disabled ]' in build_preflight_block(_spec(config))

    slug = SyncEndpointSlug("photos-in-place-snapshots")
    written = config.sync_endpoints[slug].model_copy(update={"written": True})
    config.sync_endpoints[slug] = written
    assert '"$NBKP_DST_SNAPDIR" = hidden ]' in build_preflight_block(_spec(config))


def test_a_place_that_is_not_set_up_aborts_the_run(tmp_path: Path) -> None:
    """As in nbkp run: the drive is there, so passing over it would lose backups."""
    config = _config("reflink", root=tmp_path)
    create_seed_sentinels(config)
    place = tmp_path / "drive/.nbkp-snapshots/photos"
    (place / ".nbkp-dst").unlink()

    result = subprocess.run(
        ["bash", "-s", "--", "--dry-run"],
        input=_script(config),
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "XDG_STATE_HOME": str(tmp_path / "state")},
    )

    assert result.returncode == 1
    assert "in-place snapshots are not set up" in result.stderr
    assert "Aborting" in result.stderr


def test_the_script_takes_the_snapshot_before_it_copies_it() -> None:
    script = _script(_config("reflink"))

    snapshot = script.index("sync_snapshot_photos() {")
    copy = script.index("sync_copy() {")
    assert snapshot < copy
    assert f"{_PLACE}/photos/latest/" in script[copy:]
