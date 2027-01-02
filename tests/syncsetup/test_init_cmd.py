"""Tests for `syncs init`, whose script runs for real on temporary directories."""

import json
import os
import subprocess
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import pytest
from typer.testing import Result

from nbkp.cli import app
from nbkp.config import (
    Config,
    DriveConfig,
    InPlaceSnapshotEngine,
    LocalVolume,
    RemoteVolume,
    ResticService,
    ResticSyncConfig,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    UdisksMountConfig,
    Volume,
    VolumeInPlaceSnapshotsConfig,
)
from nbkp.config.protocol.sync_endpoint import SnapshotEngine
from nbkp.config.testkit import write_config
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.syncsetup.script import WRONG_PLACE_EXIT, generate_script, locate_script
from tests.fakes import FakeCommandRunner, completed, fake_runtime
from tests.fixtures.cli import runner

_UUID = "44444444-4444-4444-8444-444444444444"


def _run_shell(
    cmd: list[str],
    volume: Volume,
    resolved: ResolvedEndpoints,
    *,
    stdin: str | None = None,
    idempotent: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run the scripts for real, and nothing else."""
    del volume, resolved, stdin, idempotent
    assert cmd[0] == "sh"
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _config(tmp_path: Path, engine: SnapshotEngine | None = None) -> Config:
    """Return photos copied to a drive, and from there to a second one."""
    snapshots = SnapshotsConfig(engine=engine) if engine is not None else None
    volumes = {
        slug: LocalVolume(slug=slug, path=str(tmp_path / slug))
        for slug in ("laptop", "first", "second")
    }
    for volume in volumes.values():
        assert volume.path is not None
        Path(volume.path).mkdir(exist_ok=True)
    return Config(
        volumes=volumes,
        sync_endpoints={
            "photos": SyncEndpoint(slug="photos", volume="laptop", subdir="my photos"),
            "relay": SyncEndpoint(
                slug="relay",
                volume="first",
                subdir="backups/photos",
                snapshots=snapshots,
            ),
            "copy": SyncEndpoint(slug="copy", volume="second", snapshots=snapshots),
        },
        syncs={
            "one": RsyncSyncConfig(slug="one", source="photos", destination="relay"),
            "two": RsyncSyncConfig(slug="two", source="relay", destination="copy"),
        },
    )


_ALLOWED = (
    *("--allow-system-disk", "laptop"),
    *("--allow-system-disk", "first"),
    *("--allow-system-disk", "second"),
)


def _invoke(
    config_dir: Path,
    config: Config,
    *args: str,
    run: Any = _run_shell,  # noqa: ANN401 -- a runner, real or fake
) -> Result:
    config_dir.mkdir(exist_ok=True)
    write_config(config_dir, config)
    return runner.invoke(
        app,
        ["syncs", "init", "-c", str(config_dir), *args],
        obj=fake_runtime(run=run),
    )


def _tree(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*")}


def test_marks_where_a_repository_is(tmp_path: Path) -> None:
    config = _config(tmp_path)
    photos = tmp_path / "laptop/my photos"
    photos.mkdir()
    (photos / "a.jpg").touch()
    service = ResticService(
        slug="history",
        type="restic",
        sync_endpoint="relay",
        credential_id="history",
    )
    backup = ResticSyncConfig(slug="one", source="photos", destination="history")
    config = config.model_copy(
        update={"services": {service.slug: service}, "syncs": {backup.slug: backup}},
    )

    result = _invoke(tmp_path / "c", config, "--apply", *_ALLOWED)

    assert result.exit_code == 0, result.output
    assert (tmp_path / "first/backups/photos/.nbkp-dst").exists()


def test_shows_what_is_missing_then_creates_it(tmp_path: Path) -> None:
    config = _config(tmp_path, "reflink")
    photos = tmp_path / "laptop/my photos"
    photos.mkdir()
    (photos / "a.jpg").touch()

    shown = _invoke(tmp_path / "config", config, *_ALLOWED)

    assert shown.exit_code == 0, shown.output
    assert "would create my photos/.nbkp-src (marks a source)" in shown.stdout
    assert "Nothing was created" in shown.stdout
    assert not _tree(tmp_path / "first")

    done = _invoke(tmp_path / "config", config, *_ALLOWED, "--apply")

    assert done.exit_code == 0, done.output
    assert _tree(tmp_path / "laptop") == {
        *(".nbkp-vol", "my photos", "my photos/a.jpg", "my photos/.nbkp-src"),
    }
    relay = "backups/photos"
    assert _tree(tmp_path / "first") == {
        *(".nbkp-vol", "backups", relay, f"{relay}/staging", f"{relay}/snapshots"),
        *(f"{relay}/latest", f"{relay}/.nbkp-src", f"{relay}/.nbkp-dst"),
    }
    assert (tmp_path / "second/latest").readlink() == Path("/dev/null")

    again = _invoke(tmp_path / "config", config, "--apply")

    # The markers now say what the option had to.
    assert again.exit_code == 0, again.output
    assert again.stdout.count("has all that its syncs need") == 3


@pytest.mark.parametrize(
    ("engine", "made"),
    [
        (None, set[str]()),
        ("hard-link", {"snapshots", "latest"}),
        ("reflink", {"staging", "snapshots", "latest"}),
    ],
)
def test_the_layout_is_that_of_the_engine(
    tmp_path: Path,
    engine: SnapshotEngine | None,
    made: set[str],
) -> None:
    args = ("-v", "second", *_ALLOWED, "--apply")

    result = _invoke(tmp_path / "config", _config(tmp_path, engine), *args)

    assert result.exit_code == 0, result.output
    assert _tree(tmp_path / "second") == {".nbkp-vol", ".nbkp-dst", *made}


def test_a_folder_that_btrfs_will_capture_is_made_a_subvolume(tmp_path: Path) -> None:
    config = _config(tmp_path)
    first = LocalVolume(
        slug="first",
        path=str(tmp_path / "first"),
        in_place_snapshots=VolumeInPlaceSnapshotsConfig(engine="btrfs"),
    )
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "btrfs").write_text('#!/bin/sh\nmkdir "$3" && touch "$3/subvolume"\n')
    (tools / "btrfs").chmod(0o755)

    def run(cmd: list[str], *_: object, **__: object) -> CompletedProcess[str]:
        env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}"}
        return subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)

    result = _invoke(
        tmp_path / "config",
        config.model_copy(update={"volumes": {**config.volumes, "first": first}}),
        *("-v", "first", *_ALLOWED, "--apply"),
        run=run,
    )

    assert result.exit_code == 0, result.output
    assert (tmp_path / "first/backups/photos/subvolume").exists()
    assert not (tmp_path / "first/.nbkp-snapshots/subvolume").exists()


def test_snapshots_without_a_latest_one_are_left_alone(tmp_path: Path) -> None:
    # A `latest` that says there is none has the next sync delete them all.
    config = _config(tmp_path, "hard-link")
    args = ("-v", "second", *_ALLOWED, "--apply")
    (tmp_path / "second/snapshots/2026-03-06T14:30:00.000Z").mkdir(parents=True)

    result = _invoke(tmp_path / "config", config, *args)

    assert result.exit_code == 1
    assert "latest is missing, but there are snapshots" in result.stdout
    assert not (tmp_path / "second/latest").is_symlink()


def test_zfs_needs_root_for_its_dataset(tmp_path: Path) -> None:
    args = ("-v", "second", *_ALLOWED, "--apply")
    config = _config(tmp_path, "zfs")

    result = _invoke(tmp_path / "config", config, *args)

    assert result.exit_code == 1
    assert "staging has to be a ZFS dataset" in result.stdout
    link = tmp_path / "second/snapshots"
    assert link.readlink() == Path("staging/.zfs/snapshot")


@pytest.mark.parametrize(
    ("engine", "snapshots"),
    [("reflink", None), ("zfs", Path("../../../my photos/.zfs/snapshot"))],
)
def test_prepares_the_place_for_the_snapshots_of_a_source(
    tmp_path: Path,
    engine: InPlaceSnapshotEngine,
    snapshots: Path | None,
) -> None:
    config = _config(tmp_path)
    laptop = LocalVolume(
        slug="laptop",
        path=str(tmp_path / "laptop"),
        in_place_snapshots=VolumeInPlaceSnapshotsConfig(
            engine=engine,
            directory="kept/history",
        ),
    )
    photos = tmp_path / "laptop/my photos"
    photos.mkdir()
    (photos / "a.jpg").touch()

    result = _invoke(
        tmp_path / "config",
        config.model_copy(update={"volumes": {**config.volumes, "laptop": laptop}}),
        *("-v", "laptop", *_ALLOWED, "--apply"),
    )

    assert result.exit_code == 0, result.output
    place = tmp_path / "laptop/kept/history/my photos"
    assert _tree(place) == {"snapshots", "latest", ".nbkp-src", ".nbkp-dst"}
    assert (place / "latest").readlink() == Path("/dev/null")
    link = place / "snapshots"
    assert (link.readlink() if link.is_symlink() else None) == snapshots


@pytest.mark.parametrize(
    ("content", "said"),
    [
        (None, "my photos does not exist, and is to be backed up"),
        ([], "my photos is empty, and is to be backed up"),
        ([".DS_Store", "lost+found"], "my photos is empty"),
    ],
)
def test_a_folder_to_back_up_is_neither_made_up_nor_marked_empty(
    tmp_path: Path,
    content: list[str] | None,
    said: str,
) -> None:
    config = _config(tmp_path)
    photos = tmp_path / "laptop/my photos"
    if content is not None:
        photos.mkdir()
        for name in content:
            (photos / name).touch()

    result = _invoke(tmp_path / "config", config, "-v", "laptop", *_ALLOWED, "--apply")

    assert result.exit_code == 1
    assert said in result.stdout
    assert not (photos / ".nbkp-src").exists()


def test_what_is_there_is_never_changed(tmp_path: Path) -> None:
    config = _config(tmp_path, "hard-link")
    second = tmp_path / "second"
    (second / "snapshots").write_text("mine")
    (second / "latest").symlink_to("snapshots/2026-01-01T00:00:00.000Z")

    result = _invoke(tmp_path / "config", config, "-v", "second", *_ALLOWED, "--apply")

    assert result.exit_code == 1
    assert "snapshots could not be created: it is not a folder" in result.stdout
    assert (second / "snapshots").read_text() == "mine"
    assert str((second / "latest").readlink()).startswith("snapshots/2026")


def _one(volume: Volume) -> Config:
    slug = volume.slug
    endpoint = f"{slug}-src"
    return Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas")},
        volumes={
            slug: volume,
            "other": LocalVolume(slug="other", path="/other"),
        },
        sync_endpoints={
            endpoint: SyncEndpoint(slug=endpoint, volume="other"),
            "to": SyncEndpoint(slug="to", volume=slug),
        },
        syncs={"s": RsyncSyncConfig(slug="s", source=endpoint, destination="to")},
    )


def test_the_disk_of_the_system_needs_a_word(tmp_path: Path) -> None:
    config = _one(LocalVolume(slug="usb", path="/"))

    result = _invoke(tmp_path, config, "-v", "usb")

    assert result.exit_code == 1
    assert "/ is on the disk of the system" in result.stdout
    assert "--allow-system-disk usb" in result.stdout


def test_a_path_that_does_not_exist(tmp_path: Path) -> None:
    config = _one(LocalVolume(slug="usb", path=str(tmp_path / "gone")))

    result = _invoke(tmp_path, config, "-v", "usb", "--apply")

    assert result.exit_code == 1
    assert "is not a folder that nbkp can open" in result.stdout
    assert not (tmp_path / "gone").exists()


def test_a_host_out_of_reach_is_skipped(tmp_path: Path) -> None:
    config = _one(RemoteVolume(slug="usb", ssh_endpoint="nas", path="/mnt/usb"))
    run = FakeCommandRunner().on("sh", returns=TimeoutError("timed out"))

    result = _invoke(tmp_path, config, "-v", "usb", "--apply", run=run)

    assert result.exit_code == 0, result.output
    assert "skipped: its host is out of reach" in result.stdout


def _drive_config() -> Config:
    mount = UdisksMountConfig(
        device_uuid=_UUID,
        drive=DriveConfig(disk="/dev/disk/by-id/usb-A"),
    )
    return _one(LocalVolume(slug="usb", path="/mnt/usb", mount=mount))


def test_a_drive_that_is_not_mounted_is_not_written_to(tmp_path: Path) -> None:
    run = FakeCommandRunner().on("test", returns=completed(1))
    args = ("-v", "usb", "--apply", "--no-mount", "--allow-system-disk", "usb")
    # What is there when nothing is mounted: a folder on the disk of the system.
    place = "/mnt/usb\n/dev/sda1 /\n/dev/sda1 /\n/dev/sda1 /\nno\n"
    run.on("sh", "-c", locate_script(), returns=completed(stdout=place))

    result = _invoke(tmp_path, _drive_config(), *args, run=run)

    assert result.exit_code == 0, result.output
    assert "skipped: it is not mounted" in result.stdout
    assert not any("apply=yes" in " ".join(command) for command in run.commands)


def test_a_disk_that_holds_another_drive_is_refused(tmp_path: Path) -> None:
    other = {
        **dict.fromkeys(("label", "partlabel", "partuuid", "size")),
        "name": "sda",
        "path": "/dev/sda",
        "type": "disk",
        "fstype": "ext4",
        "uuid": _UUID.replace("4", "5"),
    }
    run = (
        FakeCommandRunner()
        .on("lsblk", returns=completed(stdout=json.dumps({"blockdevices": [other]})))
        .on("readlink", returns=completed(stdout="/dev/sda\n"))
    )
    args = ("-v", "usb", "--apply", "--no-mount")

    result = _invoke(tmp_path, _drive_config(), *args, run=run)

    assert result.exit_code == 1
    assert "its drive is not what the config says" in result.stdout


def test_the_script_stops_when_the_place_has_changed(tmp_path: Path) -> None:
    script = generate_script(str(tmp_path), "/dev/sdz1 /mnt/usb", [], apply=True)

    done = subprocess.run(["sh", "-c", script], capture_output=True, check=False)

    assert done.returncode == WRONG_PLACE_EXIT
