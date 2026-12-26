"""
The macOS mount engines, on real encrypted images and volumes.

macOS makes both without root. An encrypted APFS volume lives in an image too, as no
test may need a drive.
"""

import plistlib
import secrets
import subprocess
import sys
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import pytest

from nbkp.config import (
    ApfsMountConfig,
    Config,
    DiskImageMountConfig,
    LocalVolume,
)
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.session import managed_mount
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.capabilities import MountCapabilities
from nbkp.mountengine.results import MountFailureKind, MountResult

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")

_PASSPHRASE = "a passphrase, with spaces"


def _run(*cmd: str) -> str:
    return subprocess.run(
        cmd,
        input=_PASSPHRASE,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _attached_disks(image: Path) -> list[str]:
    listed = plistlib.loads(_run("hdiutil", "info", "-plist").encode())
    return [
        attached["system-entities"][0]["dev-entry"]
        for attached in listed["images"]
        if Path(attached["image-path"]).resolve() == image.resolve()
    ]


def _eject(image: Path) -> None:
    for disk in _attached_disks(image):
        with suppress(subprocess.CalledProcessError):
            _run("diskutil", "eject", disk)


@dataclass(frozen=True)
class Encrypted:
    """An encrypted volume that is locked, and what nbkp mounts it with."""

    name: str
    mount: ApfsMountConfig | DiskImageMountConfig

    def config(self, path: str | None = None) -> Config:
        volume = LocalVolume(slug="secret", path=path, mount=self.mount)
        return Config(volumes={"secret": volume})

    def status(self) -> MountCapabilities:
        [volume] = self.config().volumes.values()
        return check_mount_status(volume, self.mount, {})


def _sparse_bundle(tmp_path: Path, name: str) -> Path:
    image = tmp_path / f"{name}.sparsebundle"
    _run(
        *("diskutil", "image", "create", "blank", "--encrypt", "--stdinpassphrase"),
        *("--size", "200m", "--volumeName", name, "--fs", "APFS", str(image)),
    )
    return image


def _dmg(tmp_path: Path, name: str) -> Path:
    image = tmp_path / f"{name}.dmg"
    _run(
        *("hdiutil", "create", "-quiet", "-encryption", "AES-256", "-stdinpass"),
        *("-size", "20m", "-fs", "Case-sensitive Journaled HFS+"),
        *("-volname", name, str(image)),
    )
    return image


def _apfs_volume(image: Path, name: str) -> str:
    """Add an encrypted volume to a new container in *image*, and return its UUID."""
    _run(
        *("diskutil", "image", "create", "blank", "--size", "3g"),
        *("--volumeName", f"{name}-container", "--fs", "APFS", str(image)),
    )
    attached = plistlib.loads(
        _run(
            "diskutil",
            "image",
            "attach",
            "--noMount",
            "--plist",
            str(image),
        ).encode(),
    )
    container = next(
        entity["dev-entry"]
        for entity in attached["system-entities"]
        if entity["content-hint"] == "Apple_APFS_Container"
    )
    _run(
        *("diskutil", "apfs", "addVolume", container, "APFS", name),
        *("-stdinpassphrase", "-nomount"),
    )
    listed = plistlib.loads(
        _run("diskutil", "apfs", "list", "-plist", container).encode(),
    )
    uuid: str = next(
        volume["APFSVolumeUUID"]
        for volume in listed["Containers"][0]["Volumes"]
        if volume["Name"] == name
    )
    return uuid


@pytest.fixture(params=["sparsebundle", "dmg", "apfs"])
def encrypted(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Encrypted]:
    # Tests run at the same time, and /Volumes is shared by all of them.
    name = f"nbkp-test-{secrets.token_hex(4)}"
    image = tmp_path / f"{name}.sparsebundle"
    try:
        match request.param:
            case "apfs":
                uuid = _apfs_volume(image, name)
                mount = ApfsMountConfig(volume_uuid=uuid, passphrase_id="test")
            case kind:
                create = _dmg if kind == "dmg" else _sparse_bundle
                image = create(tmp_path, name)
                mount = DiskImageMountConfig(image=str(image), passphrase_id="test")
        yield Encrypted(name, mount)
    finally:
        _eject(image)


def _mount(config: Config, passphrase: str = _PASSPHRASE) -> MountResult:
    [result] = mount_volumes(config, {}, lambda _: passphrase)
    return result


def _state(status: MountCapabilities) -> tuple[bool | None, bool | None, bool | None]:
    return status.device_present, status.unlocked, status.mounted


def test_unlocks_mounts_and_locks_again(encrypted: Encrypted) -> None:
    config = encrypted.config()
    assert _state(encrypted.status()) == (True, False, False)

    mounted = _mount(config)

    assert mounted.success, mounted
    assert mounted.effective_path == f"/Volumes/{encrypted.name}"
    (Path(mounted.effective_path) / "file").write_text("content")
    assert _state(encrypted.status()) == (True, True, True)
    [umounted] = umount_volumes(config, {})
    assert umounted.success, umounted
    assert _state(encrypted.status()) == (True, False, False)


def test_a_wrong_passphrase_fails_without_a_dialog(encrypted: Encrypted) -> None:
    # A dialog would hold the command until its time limit, and so the test.
    result = _mount(encrypted.config(), "wrong")

    assert result.failure_reason == MountFailureKind.UNLOCK_FAILED
    assert result.failure is not None
    assert result.failure.timed_out is None
    assert _state(encrypted.status()) == (True, False, False)


def test_mounts_at_the_path_of_the_config(encrypted: Encrypted, tmp_path: Path) -> None:
    mountpoint = tmp_path / "mountpoint"
    mountpoint.mkdir()

    result = _mount(encrypted.config(str(mountpoint)))

    assert result.success, result
    assert mountpoint.is_mount()
    [umounted] = umount_volumes(encrypted.config(str(mountpoint)), {})
    assert umounted.success, umounted


def test_a_volume_already_mounted_is_left_mounted(encrypted: Encrypted) -> None:
    config = encrypted.config()
    assert _mount(config).success

    with managed_mount(config, {}, lambda _: _PASSPHRASE):
        pass

    assert _state(encrypted.status()) == (True, True, True)


def test_a_file_left_open_keeps_the_volume_mounted(encrypted: Encrypted) -> None:
    config = encrypted.config()
    mounted = _mount(config)
    assert mounted.effective_path is not None

    with (Path(mounted.effective_path) / "open").open("w"):
        [umounted] = umount_volumes(config, {})

    assert not umounted.success
    assert umounted.failure is not None
    assert umounted.failure.message not in {None, ""}
