"""Tests for `nbkp init` and `nbkp lock`, on real folders."""

import json
import shutil
import stat
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any
from uuid import UUID, uuid4

import pytest
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    Config,
    DiskImageMountConfig,
    LocalVolume,
    RsyncSyncConfig,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    UdisksMountConfig,
    Volume,
    VolumeSlug,
    is_identified,
    is_same_drive,
)
from nbkp.config.testkit import write_config
from nbkp.lockfile import Lock, read_lock_file
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.sentinel import Sentinel, parse_sentinel, render_sentinel
from tests.fakes import FakeCommandRunner, completed, fake_runtime
from tests.fixtures.cli import runner
from tests.fixtures.shell import run_shell


class _Setup:
    """Two folders of a laptop, each copied to one of a drive, all in a directory."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.config_dir = root / "config"
        self.run: VolumeCommandRunner = run_shell
        for name in ("docs", "photos"):
            (root / "laptop" / name).mkdir(parents=True)
            (root / "laptop" / name / "a").touch()
        (root / "usb").mkdir()
        self.config = Config(
            volumes={
                slug: LocalVolume(slug=slug, path=str(root / slug))
                for slug in ("laptop", "usb")
            },
            sync_endpoints={
                slug: SyncEndpoint(slug=slug, volume=volume, subdir=subdir)
                for slug, volume, subdir in (
                    ("docs", "laptop", "docs"),
                    ("photos", "laptop", "photos"),
                    ("docs-copy", "usb", "docs"),
                    ("photos-copy", "usb", "photos"),
                )
            },
            syncs={
                slug: RsyncSyncConfig(
                    slug=slug,
                    source=slug,
                    destination=f"{slug}-copy",
                )
                for slug in ("docs", "photos")
            },
        )

    def init(self, *args: str) -> Result:
        allowed = [
            arg for v in self.config.volumes for arg in ("--allow-system-disk", v)
        ]
        return self._invoke("init", *allowed, *args)

    def init_all(self) -> None:
        """Give an id to everything, as a person who has looked."""
        names = [arg for v in self.config.volumes for arg in ("--volume", v)]
        result = self.init(*names)
        assert result.exit_code == 0, result.output

    def record(self, *args: str) -> Result:
        return self._invoke("lock", *args)

    def _invoke(self, command: str, *args: str) -> Result:
        self.config_dir.mkdir(exist_ok=True)
        write_config(self.config_dir, self.config)
        return runner.invoke(
            app,
            [command, "-c", str(self.config_dir), *args],
            obj=fake_runtime(run=self.run),
        )

    def statuses(self) -> dict[str, str]:
        """Return the status of each place, next to the lock."""
        result = self.record("-o", "json", "--dry-run")
        volumes: list[dict[str, Any]] = json.loads(result.stdout)["volumes"]
        return {p["name"]: p["status"] for v in volumes for p in v["places"]}

    def with_endpoints(self, **endpoints: SyncEndpoint) -> None:
        """Change some of the sync endpoints in the config."""
        changed = {**self.config.sync_endpoints, **endpoints}
        self.config = self.config.model_copy(update={"sync_endpoints": changed})

    def endpoint(self, name: str) -> SyncEndpoint:
        return self.config.sync_endpoints[SyncEndpointSlug(name)]

    @property
    def lock(self) -> Lock:
        return read_lock_file(self.config_dir / "nbkp.lock")

    def volume_id(self, name: str) -> UUID:
        return self.lock.volumes[VolumeSlug(name)].id

    def endpoint_id(self, name: str) -> UUID:
        return self.lock.sync_endpoints[SyncEndpointSlug(name)].id

    def sentinel(self, path: str) -> Sentinel | None:
        return parse_sentinel((self.root / path).read_text())


@pytest.fixture
def setup(tmp_path: Path) -> _Setup:
    return _Setup(tmp_path)


@pytest.fixture
def locked(setup: _Setup) -> _Setup:
    setup.init_all()
    result = setup.record()
    assert result.exit_code == 0, result.output
    return setup


def test_every_place_gets_its_own_id_and_the_lock_has_them(locked: _Setup) -> None:
    lock = locked.lock

    places = [*lock.volumes.values(), *lock.sync_endpoints.values()]
    assert len({place.id for place in places}) == 6
    assert {place.id.version for place in places} == {4}
    for path, place_id in (
        ("usb/.nbkp-vol", locked.volume_id("usb")),
        ("laptop/docs/.nbkp-src", locked.endpoint_id("docs")),
        ("usb/docs/.nbkp-dst", locked.endpoint_id("docs-copy")),
    ):
        assert locked.sentinel(path) == Sentinel(id=place_id)
    copy = lock.sync_endpoints[SyncEndpointSlug("docs-copy")]
    assert copy.sources == (locked.endpoint_id("docs"),)
    mode = (locked.root / "usb/docs/.nbkp-dst").stat().st_mode
    # A check of the permissions of the drive relies on it.
    assert not mode & stat.S_IXUSR


def test_init_leaves_the_lock_alone_and_lock_the_drives(setup: _Setup) -> None:
    refused = setup.record()

    assert refused.exit_code == 1
    assert "nbkp init --volume usb --allow-system-disk usb" in refused.stdout
    assert not list((setup.root / "usb").iterdir())

    setup.init_all()

    assert not (setup.config_dir / "nbkp.lock").exists()


def test_doing_it_again_changes_nothing(locked: _Setup) -> None:
    before = locked.lock

    assert "Nothing is missing" in locked.init("--all").stdout
    assert "has nothing to add" in locked.record().stdout
    assert locked.lock == before


@pytest.mark.parametrize("args", [(), ("--all", "--dry-run"), ("-v", "usb", "-n")])
def test_what_only_shows_writes_nothing(setup: _Setup, args: tuple[str, ...]) -> None:
    setup.init(*args)

    assert not list((setup.root / "usb").iterdir())
    setup.init_all()
    assert setup.record("--dry-run").exit_code == 0
    assert not (setup.config_dir / "nbkp.lock").exists()


def test_a_path_alone_does_not_say_which_drive_it_is(setup: _Setup) -> None:
    shown, refused = setup.init(), setup.init("--all")

    assert (shown.exit_code, refused.exit_code) == (0, 1)
    assert "does not say which drive it is on" in refused.stdout
    assert "add --volume usb" in refused.stdout
    assert not list((setup.root / "usb").iterdir())


def test_a_drive_gets_its_id_before_any_sync_uses_it(setup: _Setup) -> None:
    setup.config = Config(volumes=setup.config.volumes)

    assert setup.init("--volume", "usb").exit_code == 0

    assert setup.sentinel("usb/.nbkp-vol") is not None


def test_a_sync_is_prepared_with_its_source_and_destination(setup: _Setup) -> None:
    setup.init("--volume", "laptop", "--volume", "usb", "--sync", "docs")
    shutil.rmtree(setup.root / "usb/photos")
    (setup.root / "laptop/photos/.nbkp-src").unlink()

    assert setup.init("--sync", "docs").exit_code == 0

    assert not (setup.root / "usb/photos").exists()
    assert not (setup.root / "laptop/photos/.nbkp-src").exists()


def test_a_destination_with_files_needs_its_sync_or_a_word(setup: _Setup) -> None:
    (setup.root / "usb/docs").mkdir()
    (setup.root / "usb/docs/old letter").touch()
    drives = ("--volume", "laptop", "--volume", "usb")

    refused = setup.init(*drives)

    assert refused.exit_code == 1
    assert "docs-copy (docs) has files" in refused.stdout
    assert "old letter" in refused.stdout
    assert not (setup.root / "usb/docs/.nbkp-dst").exists()
    # The others are not held up by it.
    assert (setup.root / "usb/photos/.nbkp-dst").exists()

    assert setup.init("--all").exit_code == 1
    assert setup.init("--all", "--allow-existing-files").exit_code == 0
    assert (setup.root / "usb/docs/old letter").exists()


def test_a_source_that_becomes_a_destination_has_files(locked: _Setup) -> None:
    syncs = locked.config.syncs
    back = RsyncSyncConfig(slug="back", source="docs-copy", destination="photos")
    (locked.root / "usb/docs/a").touch()
    locked.config = locked.config.model_copy(
        update={"syncs": {"docs": syncs[SyncSlug("docs")], "back": back}},
    )

    assert locked.init("--all").exit_code == 1
    assert not (locked.root / "laptop/photos/.nbkp-dst").exists()


def test_older_sentinels_get_an_id(setup: _Setup) -> None:
    (setup.root / "usb/docs").mkdir()
    for path in ("laptop/.nbkp-vol", "usb/.nbkp-vol", "usb/docs/.nbkp-dst"):
        (setup.root / path).touch()

    setup.init_all()

    assert setup.sentinel("usb/docs/.nbkp-dst") is not None


def test_an_older_sentinel_does_not_vouch_for_the_disk(setup: _Setup) -> None:
    (setup.root / "usb/.nbkp-vol").touch()
    (setup.root / "config").mkdir()
    write_config(setup.config_dir, setup.config)

    result = runner.invoke(
        app,
        ["init", "-c", str(setup.config_dir), "--volume", "usb"],
        obj=fake_runtime(run=run_shell),
    )

    assert result.exit_code == 1
    assert "is on the disk of the system" in result.stdout


def test_another_drive_is_only_taken_by_its_name(locked: _Setup) -> None:
    lock, before = locked.lock, locked.volume_id("usb")
    usb = locked.root / "usb"
    usb.rename(locked.root / "old")
    usb.mkdir()

    refused = locked.init("--all")

    assert refused.exit_code == 1
    assert "has an id in nbkp.lock, and none there" in refused.stdout
    assert not list(usb.iterdir())
    # Nor does a sync bring its drive.
    assert locked.init("--sync", "docs").exit_code == 1
    assert not list(usb.iterdir())

    assert locked.init("--volume", "usb").exit_code == 0
    assert locked.lock == lock
    conflict = locked.record()
    assert conflict.exit_code == 1
    assert "this volume is not the one that the lock has" in conflict.stdout
    assert locked.lock == lock

    accepted = locked.record("--volume", "usb")

    assert accepted.exit_code == 0, accepted.output
    assert locked.volume_id("usb") != before
    assert set(locked.statuses().values()) == {"locked"}


def test_a_known_drive_that_became_another_gets_nothing(locked: _Setup) -> None:
    text = render_sentinel(Sentinel(id=uuid4()))
    (locked.root / "usb/.nbkp-vol").write_text(text)
    (locked.root / "usb/docs/.nbkp-dst").unlink()

    result = locked.init("--volume", "usb")

    assert result.exit_code == 1
    assert "nothing is written to this volume" in result.stdout
    assert (locked.root / "usb/.nbkp-vol").read_text() == text
    assert not (locked.root / "usb/docs/.nbkp-dst").exists()


def test_one_mistake_stops_its_volume_and_not_the_others(setup: _Setup) -> None:
    (setup.root / "laptop/docs/a").unlink()

    result = setup.init("--volume", "laptop", "--volume", "usb")

    assert result.exit_code == 1
    assert not (setup.root / "laptop/.nbkp-vol").exists()
    assert (setup.root / "usb/.nbkp-vol").exists()


def test_a_lost_lock_is_made_again_from_the_drives(locked: _Setup) -> None:
    before = locked.lock
    (locked.config_dir / "nbkp.lock").unlink()

    assert set(locked.statuses().values()) == {"not-locked"}
    assert locked.record().exit_code == 0
    assert locked.lock == before


def _run_with(probes: FakeCommandRunner) -> VolumeCommandRunner:
    """Return a runner of the scripts for real, with *probes* for the drives."""

    def run(
        cmd: list[str],
        volume: Volume,
        resolved_endpoints: ResolvedEndpoints,
        *,
        stdin: str | None = None,
        idempotent: bool = False,
    ) -> CompletedProcess[str]:
        runner = run_shell if cmd[0] == "sh" else probes
        return runner(
            cmd,
            volume,
            resolved_endpoints,
            stdin=stdin,
            idempotent=idempotent,
        )

    return run


def _with_drive(setup: _Setup) -> None:
    mount = UdisksMountConfig(device_uuid="44444444-4444-4444-8444-444444444444")
    drive = LocalVolume(slug="usb", mount=mount)
    volumes = {**setup.config.volumes, "usb": drive}
    setup.config = setup.config.model_copy(update={"volumes": volumes})


def test_a_drive_that_could_not_be_read_is_not_called_another_one(
    locked: _Setup,
) -> None:
    _with_drive(locked)
    broken = completed(1, stderr="lsblk: cannot open")
    locked.run = _run_with(FakeCommandRunner().on("lsblk", returns=broken))

    result = locked.record("--no-mount")

    assert result.exit_code == 1
    assert "could not look at it" in result.stdout
    assert "lsblk: cannot open" in result.stdout


def test_a_drive_that_is_away_keeps_its_entry(locked: _Setup) -> None:
    before = locked.lock
    _with_drive(locked)
    locked.run = _run_with(FakeCommandRunner())

    result = locked.record("--no-mount")

    assert "skipped: it is not mounted" in result.stdout
    assert locked.lock == before

    reset = locked.record("--no-mount", "--reset")

    assert "usb: no longer recorded, as it is away" in reset.stdout
    assert set(locked.lock.volumes) == {"laptop"}


def test_swapped_folders_are_refused_even_by_name(locked: _Setup) -> None:
    before = locked.lock
    locked.with_endpoints(
        docs=locked.endpoint("docs").model_copy(update={"subdir": "photos"}),
        photos=locked.endpoint("photos").model_copy(update={"subdir": "docs"}),
    )

    result = locked.record("--sync", "docs")

    assert result.exit_code == 1
    assert "docs (photos) is photos, by its id" in result.stdout
    assert locked.init("--sync", "docs").exit_code == 1
    assert locked.lock == before


def test_swapped_sources_are_refused_until_their_syncs_are_named(
    locked: _Setup,
) -> None:
    syncs = {
        slug: RsyncSyncConfig(slug=slug, source=source, destination=f"{slug}-copy")
        for slug, source in (("docs", "photos"), ("photos", "docs"))
    }
    locked.config = locked.config.model_copy(update={"syncs": syncs})

    refused = locked.record()

    assert refused.exit_code == 1
    assert "docs-copy is a copy of docs" in refused.stdout
    assert "nbkp lock --sync docs" in refused.stdout

    accepted = locked.record("--sync", "docs", "--sync", "photos")

    assert accepted.exit_code == 0, accepted.output
    copy = locked.lock.sync_endpoints[SyncEndpointSlug("docs-copy")]
    assert copy.sources == (locked.endpoint_id("photos"),)


def test_a_folder_copied_with_its_marker_is_not_a_second_one(setup: _Setup) -> None:
    setup.init_all()
    usb = setup.root / "usb"
    shutil.rmtree(usb / "photos")
    shutil.copytree(usb / "docs", usb / "photos")

    assert setup.statuses()["photos-copy"] == "of-another-name"


@pytest.mark.parametrize("output", ["human", "json"])
def test_what_was_renamed_is_pruned_before_anything_else(
    locked: _Setup,
    output: str,
) -> None:
    before = locked.endpoint_id("photos")
    pictures = locked.endpoint("photos").model_copy(update={"slug": "pictures"})
    config = locked.config
    endpoints = {k: v for k, v in config.sync_endpoints.items() if k != "photos"}
    photos = config.syncs[SyncSlug("photos")].model_copy(update={"source": "pictures"})
    locked.config = config.model_copy(
        update={
            "sync_endpoints": {**endpoints, "pictures": pictures},
            "syncs": {**config.syncs, "photos": photos},
        },
    )

    refused = locked.record("-o", output)

    assert refused.exit_code == 1
    assert "sync endpoints photos" in refused.output
    assert "nbkp lock --prune" in refused.output

    shown = locked.record("--prune", "--dry-run", "-o", output)
    assert shown.exit_code == 0
    assert "photos" in locked.lock.sync_endpoints
    assert locked.record("--prune", "-o", output).exit_code == 0
    assert "photos" not in locked.lock.sync_endpoints

    assert locked.record().exit_code == 0
    # Its destinations need nothing, as the id is the same.
    assert locked.endpoint_id("pictures") == before


def test_a_sentinel_that_is_not_understood_has_to_be_named(locked: _Setup) -> None:
    (locked.root / "usb/docs/.nbkp-dst").write_text("version: 9\nid: 7\n")

    assert locked.statuses()["docs-copy"] == "not-understood"
    assert locked.init("--all").exit_code == 1
    assert locked.init("--sync", "docs").exit_code == 0
    assert locked.sentinel("usb/docs/.nbkp-dst") is not None


def test_a_marker_is_never_written_through_a_link(setup: _Setup) -> None:
    target = setup.root / "mine"
    target.write_text("mine")
    (setup.root / "usb/.nbkp-vol").symlink_to(target)

    assert setup.init("--volume", "usb").exit_code == 1
    assert target.read_text() == "mine"
    assert setup.record().exit_code == 1


@pytest.mark.parametrize(
    "args",
    [
        ("init", "--all", "--volume", "usb"),
        ("lock", "--prune", "--reset"),
        ("lock", "--prune", "--volume", "usb"),
    ],
)
def test_options_that_contradict_each_other(
    setup: _Setup,
    args: tuple[str, ...],
) -> None:
    command, *options = args
    run = setup.init if command == "init" else setup.record

    assert run(*options).exit_code == 2


@pytest.mark.parametrize("output", ["human", "json"])
@pytest.mark.parametrize("command", ["init", "lock", "prune"])
def test_a_lock_file_that_is_not_understood_stops_it(
    setup: _Setup,
    command: str,
    output: str,
) -> None:
    setup.config_dir.mkdir()
    (setup.config_dir / "nbkp.lock").write_text("version: 9\n")

    match command:
        case "init":
            result = setup.init("--all", "-o", output)
        case "prune":
            result = setup.record("--prune", "-o", output)
        case _:
            result = setup.record("-o", output)

    assert result.exit_code == 2
    assert "nbkp does not understand" in result.output
    assert not list((setup.root / "usb").iterdir())


def test_one_drive_can_have_two_names(tmp_path: Path) -> None:
    mount = DiskImageMountConfig(image="/images/a.dmg", volume_uuid=str(uuid4()))
    here, there = (
        LocalVolume(slug=slug, path=str(tmp_path), mount=mount)
        for slug in ("here", "there")
    )

    assert is_same_drive(here, there)
    assert not is_same_drive(here, there.model_copy(update={"mount": None}))


@pytest.mark.parametrize(
    ("image", "volume_uuid", "expected"),
    [
        ("/drive/a.dmg", None, False),
        ("/drive/a.dmg", "0b6e2f4c-0000-4000-8000-000000000001", True),
        ("/elsewhere/a.dmg", None, True),
    ],
)
def test_an_image_is_known_by_what_it_is_on(
    image: str,
    volume_uuid: str | None,
    *,
    expected: bool,
) -> None:
    mount = DiskImageMountConfig(image=image, volume_uuid=volume_uuid)
    volumes = {
        VolumeSlug("drive"): LocalVolume(slug="drive", path="/drive"),
        VolumeSlug("image"): LocalVolume(slug="image", mount=mount),
    }

    assert is_identified(VolumeSlug("image"), volumes) is expected
    assert not is_identified(VolumeSlug("drive"), volumes)
