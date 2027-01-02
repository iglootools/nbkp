"""What ``run`` and ``preflight check`` do about ``nbkp.lock``, on real folders."""

import json
import os
from typing import Any
from uuid import UUID, uuid4

import pytest
from typer.testing import Result

from nbkp.config import SyncEndpoint, SyncSlug
from nbkp.lockfile import write_lock_file
from nbkp.sentinel import Sentinel, render_sentinel
from tests.identity.places import PlacesSetup, run_with
from tests.preflight.fake_hosts import healthy_host


@pytest.fixture(autouse=True)
def healthy_laptop(setup: PlacesSetup) -> None:
    """Answer the checks of the tools, and run the scripts for real."""
    setup.run = run_with(healthy_host())


def _failures(result: Result) -> dict[str, str | None]:
    results: list[dict[str, Any]] = json.loads(result.stdout)["results"]
    return {r["sync_slug"]: r["failure"] for r in results}


def _lock_said(result: Result) -> dict[str, Any]:
    said: dict[str, Any] = json.loads(result.stdout)["lock"]
    return said


def _swap(setup: PlacesSetup, *markers: str) -> UUID:
    """Give another id to the place with *markers*, as another one has."""
    other = uuid4()
    for marker in markers:
        (setup.root / marker).write_text(render_sentinel(Sentinel(id=other)))
    return other


def test_a_run_records_what_is_new_to_the_lock(setup: PlacesSetup) -> None:
    setup.init_all()

    result = setup.invoke("run")

    assert result.exit_code == 0, result.output
    assert "Recorded in nbkp.lock:" in result.stdout
    assert set(setup.statuses().values()) == {"locked"}
    copy = setup.lock.sync_endpoints[setup.endpoint("docs-copy").slug]
    assert copy.sources == (setup.endpoint_id("docs"),)
    # Nothing is new any more.
    assert "nbkp.lock" not in setup.invoke("run").stdout


@pytest.mark.parametrize("command", ["run --dry-run", "preflight check"])
def test_what_changes_nothing_leaves_the_lock_alone(
    setup: PlacesSetup,
    command: str,
) -> None:
    setup.init_all()

    result = setup.invoke(command, "-o", "json")

    assert result.exit_code == 0, result.output
    said = _lock_said(result)
    assert said["recording"] == "left-out"
    assert {n["name"] for n in said["new"]} >= {"laptop", "usb", "docs", "photos-copy"}
    assert not (setup.config_dir / "nbkp.lock").exists()


def test_older_sentinels_stop_every_sync_until_init(setup: PlacesSetup) -> None:
    for marker in (
        "laptop/.nbkp-vol",
        "usb/.nbkp-vol",
        "laptop/docs/.nbkp-src",
        "laptop/photos/.nbkp-src",
    ):
        (setup.root / marker).touch()

    result = setup.invoke("run", "-o", "json")

    assert result.exit_code == 1
    assert _failures(result) == {"docs": "preflight", "photos": "preflight"}
    assert setup.rsync.calls == []
    # Here, both are on the disk of the system, which init has to be told.
    conflicts = _lock_said(result)["conflicts"]
    assert {c["volume"]: c["status"] for c in conflicts} == {
        "laptop": "on-system-disk",
        "usb": "on-system-disk",
    }
    assert all("nbkp init" in c["message"] for c in conflicts), conflicts


def test_another_drive_stops_the_syncs_that_use_it(locked: PlacesSetup) -> None:
    before = locked.lock
    _swap(locked, "usb/.nbkp-vol")

    result = locked.invoke("run", "-o", "json")

    assert result.exit_code == 1
    assert _failures(result) == {"docs": "preflight", "photos": "preflight"}
    assert locked.rsync.calls == []
    assert locked.lock == before


def test_another_folder_stops_its_sync_alone(locked: PlacesSetup) -> None:
    before = locked.lock
    _swap(locked, "usb/docs/.nbkp-dst")

    result = locked.invoke("run", "-o", "json")

    assert result.exit_code == 1
    assert _failures(result) == {"docs": "preflight", "photos": None}
    assert locked.rsync.synced == ["photos"]
    assert locked.lock == before


def test_a_dry_run_only_warns_of_a_conflict(locked: PlacesSetup) -> None:
    _swap(locked, "usb/.nbkp-vol")

    result = locked.invoke("run", "--dry-run")

    assert result.exit_code == 0, result.output
    assert "Conflicts with nbkp.lock:" in result.stdout
    assert locked.rsync.synced == ["docs", "photos"]


def test_a_destination_does_not_become_the_copy_of_something_else(
    locked: PlacesSetup,
) -> None:
    """As after ``source`` was changed by mistake in the config."""
    docs = locked.config.syncs[SyncSlug("docs")]
    changed = docs.model_copy(update={"source": "photos"})
    syncs = {**locked.config.syncs, "docs": changed}
    locked.config = locked.config.model_copy(update={"syncs": syncs})

    result = locked.invoke("run", "-o", "json")

    assert result.exit_code == 1
    assert _failures(result) == {"docs": "preflight", "photos": None}
    [conflict] = _lock_said(result)["conflicts"]
    assert conflict["sync_endpoint"] == "docs-copy"
    assert conflict["status"] == "another-source"


@pytest.mark.parametrize("command", ["run", "preflight check"])
def test_what_is_left_over_fails_before_any_check(
    locked: PlacesSetup,
    command: str,
) -> None:
    write_lock_file(
        locked.config_dir / "nbkp.lock",
        locked.lock.with_endpoint(
            SyncEndpoint(slug="former", volume="usb").slug,
            uuid4(),
        ),
    )

    result = locked.invoke(command, "-o", "json")

    assert result.exit_code == 1
    error = json.loads(result.stdout)["error"]
    assert error["reason"] == "lock-has-leftovers"
    assert "nbkp lock --prune" in error["message"]
    assert locked.rsync.calls == []

    warned = locked.invoke("run", "--dry-run")
    assert warned.exit_code == 0, warned.output
    assert "nbkp lock --prune" in warned.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_without_a_lock_to_write_only_what_is_new_stops(locked: PlacesSetup) -> None:
    without_photos = locked.lock.without(
        [],
        [locked.endpoint(name).slug for name in ("photos", "photos-copy")],
    )
    write_lock_file(locked.config_dir / "nbkp.lock", without_photos)
    # The config is written first, then nothing may be.
    assert locked.invoke("preflight check").exit_code == 0
    locked.write_config = False
    locked.config_dir.chmod(0o500)
    try:
        result = locked.invoke("run", "-o", "json")
    finally:
        locked.config_dir.chmod(0o700)

    assert result.exit_code == 1
    assert _failures(result) == {"docs": None, "photos": "preflight"}
    assert _lock_said(result)["recording"] == "failed"
    assert locked.rsync.synced == ["docs"]


def test_a_lock_that_nothing_can_read_stops_the_run(locked: PlacesSetup) -> None:
    (locked.config_dir / "nbkp.lock").write_text("version: 99\n")

    result = locked.invoke("run")

    assert result.exit_code == 2
    assert "nbkp.lock" in result.stderr
    assert locked.rsync.calls == []


def test_a_script_warns_of_the_syncs_that_it_leaves_out(setup: PlacesSetup) -> None:
    setup.init_all()

    before = setup.invoke("sh")
    assert setup.record().exit_code == 0
    after = setup.invoke("sh")

    assert before.exit_code == after.exit_code == 0
    assert "the script leaves out docs, photos" in before.stderr
    assert after.stderr == ""
    assert f'id: "{setup.volume_id("usb")}"' in after.stdout
