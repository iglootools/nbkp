"""
The macOS mount engines, on real images and volumes, encrypted or not.

macOS makes both without root. An APFS volume lives in an image too, as no
test may need a drive. The tests of VeraCrypt are skipped where it is not
installed.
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
    VeraCryptMountConfig,
)
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.session import managed_mount
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.capabilities import MountCapabilities
from nbkp.mountengine.results import MountFailureKind, MountResult
from nbkp.mountengine.veracrypt.checks import VERACRYPT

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


def _veracrypt(*args: str) -> str:
    return _run(VERACRYPT, "--text", "--non-interactive", *args)


def _close_veracrypt(image: Path) -> None:
    # It fails while the volume is mounted, and when it is not open.
    with suppress(subprocess.CalledProcessError):
        for listed in _veracrypt("--list").splitlines():
            if str(image) in listed:
                device = next(p for p in listed.split() if p.startswith("/dev/"))
                with suppress(subprocess.CalledProcessError):
                    _run("diskutil", "unmount", device)
        _veracrypt("--dismount", str(image))


@dataclass(frozen=True)
class ClosedVolume:
    """A volume that is locked or detached, and what nbkp mounts it with."""

    name: str
    mount: ApfsMountConfig | DiskImageMountConfig | VeraCryptMountConfig

    def config(self, path: str | None = None) -> Config:
        volume = LocalVolume(slug="secret", path=path, mount=self.mount)
        return Config(volumes={"secret": volume})

    def status(self) -> MountCapabilities:
        [volume] = self.config().volumes.values()
        return check_mount_status(volume, self.mount, {})


def _close(image: Path) -> None:
    if image.is_file() and Path(VERACRYPT).exists():
        _close_veracrypt(image)
    _eject(image)


def _sparse_bundle(tmp_path: Path, name: str, *, encrypted: bool = True) -> Path:
    image = tmp_path / f"{name}.sparsebundle"
    _run(
        *("diskutil", "image", "create", "blank"),
        *(("--encrypt", "--stdinpassphrase") if encrypted else ()),
        *("--size", "200m", "--volumeName", name, "--fs", "APFS", str(image)),
    )
    return image


def _dmg(tmp_path: Path, name: str, *, encrypted: bool = True) -> Path:
    image = tmp_path / f"{name}.dmg"
    _run(
        *("hdiutil", "create", "-quiet"),
        *(("-encryption", "AES-256", "-stdinpass") if encrypted else ()),
        *("-size", "20m", "-fs", "Case-sensitive Journaled HFS+"),
        *("-volname", name, str(image)),
    )
    return image


def _sparse_image(tmp_path: Path, name: str) -> Path:
    image = tmp_path / f"{name}.sparseimage"
    _run(
        *("hdiutil", "create", "-quiet", "-type", "SPARSE", "-size", "20m"),
        *("-fs", "HFS+", "-volname", name, str(image)),
    )
    return image


def _apfs_volume(image: Path, name: str, *, encrypted: bool = True) -> str:
    """Add a volume to a new container in *image*, and return its UUID."""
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
        *(("-stdinpassphrase",) if encrypted else ()),
        "-nomount",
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


def _veracrypt_volume(
    image: Path,
    name: str,
    *,
    newfs: str = "newfs_hfs",
    pim: int = 0,
) -> None:
    """Create a volume at *image*, whose filesystem *newfs* makes, and close it."""
    if not Path(VERACRYPT).exists():
        pytest.skip("needs VeraCrypt")
    options = ["--stdin", f"--pim={pim}", "--keyfiles=", "--filesystem=none"]
    _veracrypt(
        *("--create", str(image), "--size=40M", "--volume-type=normal"),
        *("--encryption=AES", "--hash=SHA-512", "--random-source=/dev/urandom"),
        *options,
    )
    _veracrypt(*options, "--protect-hidden=no", "--mount", str(image))
    [listed] = [
        line for line in _veracrypt("--list").splitlines() if str(image) in line
    ]
    _run(newfs, "-v", name, next(p for p in listed.split() if p.startswith("/dev/")))
    _veracrypt("--dismount", str(image))


@pytest.fixture(params=["sparsebundle", "dmg", "apfs", "veracrypt"])
def encrypted(
    request: pytest.FixtureRequest,
    tmp_path: Path,
) -> Iterator[ClosedVolume]:
    # Tests run at the same time, and /Volumes is shared by all of them.
    name = f"nbkp-test-{secrets.token_hex(4)}"
    image = tmp_path / f"{name}.sparsebundle"
    try:
        match request.param:
            case "apfs":
                uuid = _apfs_volume(image, name)
                mount = ApfsMountConfig(volume_uuid=uuid, passphrase_id="test")
            case "veracrypt":
                _veracrypt_volume(image, name)
                mount = VeraCryptMountConfig(image=str(image), passphrase_id="test")
            case kind:
                create = _dmg if kind == "dmg" else _sparse_bundle
                image = create(tmp_path, name)
                mount = DiskImageMountConfig(image=str(image), passphrase_id="test")
        yield ClosedVolume(name, mount)
    finally:
        _close(image)


@pytest.fixture(params=["sparsebundle", "dmg", "sparseimage"])
def plain_image(
    request: pytest.FixtureRequest,
    tmp_path: Path,
) -> Iterator[ClosedVolume]:
    name = f"nbkp-test-{secrets.token_hex(4)}"
    image = tmp_path / f"{name}.{request.param}"
    try:
        match request.param:
            case "sparsebundle":
                _sparse_bundle(tmp_path, name, encrypted=False)
            case "dmg":
                _dmg(tmp_path, name, encrypted=False)
            case _:
                _sparse_image(tmp_path, name)
        yield ClosedVolume(name, DiskImageMountConfig(image=str(image)))
    finally:
        _eject(image)


def _no_passphrase(passphrase_id: str) -> str:
    raise AssertionError(passphrase_id)


def _mount(config: Config, passphrase: str = _PASSPHRASE) -> MountResult:
    [result] = mount_volumes(config, {}, lambda _: passphrase)
    return result


def _state(status: MountCapabilities) -> tuple[bool | None, bool | None, bool | None]:
    return status.device_present, status.unlocked, status.mounted


def test_unlocks_mounts_and_locks_again(encrypted: ClosedVolume) -> None:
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


def test_a_wrong_passphrase_fails_without_a_dialog(encrypted: ClosedVolume) -> None:
    # A dialog would hold the command until its time limit, and so the test.
    result = _mount(encrypted.config(), "wrong")

    assert result.failure_reason == MountFailureKind.UNLOCK_FAILED
    assert result.failure is not None
    assert result.failure.timed_out is None
    assert _state(encrypted.status()) == (True, False, False)


def test_mounts_at_the_path_of_the_config(
    encrypted: ClosedVolume,
    tmp_path: Path,
) -> None:
    mountpoint = tmp_path / "mountpoint"
    mountpoint.mkdir()

    result = _mount(encrypted.config(str(mountpoint)))

    assert result.success, result
    assert mountpoint.is_mount()
    [umounted] = umount_volumes(encrypted.config(str(mountpoint)), {})
    assert umounted.success, umounted


def test_a_volume_already_mounted_is_left_mounted(encrypted: ClosedVolume) -> None:
    config = encrypted.config()
    assert _mount(config).success

    with managed_mount(config, {}, lambda _: _PASSPHRASE):
        pass

    assert _state(encrypted.status()) == (True, True, True)


def test_a_file_left_open_keeps_the_volume_mounted(encrypted: ClosedVolume) -> None:
    config = encrypted.config()
    mounted = _mount(config)
    assert mounted.effective_path is not None

    with (Path(mounted.effective_path) / "open").open("w"):
        [umounted] = umount_volumes(config, {})

    assert not umounted.success
    assert umounted.failure is not None
    assert umounted.failure.message not in {None, ""}


def test_attaches_mounts_and_detaches_an_unencrypted_image(
    plain_image: ClosedVolume,
) -> None:
    config = plain_image.config()
    assert plain_image.status().attached is False

    with managed_mount(config, {}, _no_passphrase) as (mounted, _):
        path = mounted.volumes["secret"].path
        assert path == f"/Volumes/{plain_image.name}"
        (Path(path) / "file").write_text("content")
        assert _state(plain_image.status()) == (True, None, True)

    assert plain_image.status().attached is False


def test_an_unencrypted_image_found_attached_is_left_attached(
    plain_image: ClosedVolume,
) -> None:
    assert isinstance(plain_image.mount, DiskImageMountConfig)
    _run("diskutil", "image", "attach", "--noMount", plain_image.mount.image)

    with managed_mount(plain_image.config(), {}, _no_passphrase):
        assert plain_image.status().mounted is True

    status = plain_image.status()
    assert (status.attached, status.mounted) == (True, False)


def test_mounts_and_unmounts_an_unencrypted_apfs_volume(tmp_path: Path) -> None:
    name = f"nbkp-test-{secrets.token_hex(4)}"
    image = tmp_path / f"{name}.sparsebundle"
    try:
        uuid = _apfs_volume(image, name, encrypted=False)
        volume = ClosedVolume(name, ApfsMountConfig(volume_uuid=uuid))
        assert _state(volume.status()) == (True, None, False)

        with managed_mount(volume.config(), {}, _no_passphrase):
            assert _state(volume.status()) == (True, None, True)

        assert _state(volume.status()) == (True, None, False)
    finally:
        _eject(image)


def test_an_encrypted_volume_without_a_passphrase_id_opens_no_dialog(
    encrypted: ClosedVolume,
) -> None:
    # A dialog would hold the command until its time limit, and so the test.
    mount = encrypted.mount.model_copy(update={"passphrase_id": None})
    volume = ClosedVolume(encrypted.name, mount)

    result = _mount(volume.config())

    assert result.failure_reason == MountFailureKind.PASSPHRASE_ID_MISSING
    assert _state(encrypted.status()) == (True, False, False)


def test_opens_a_veracrypt_volume_with_a_pim_that_holds_apfs(tmp_path: Path) -> None:
    # VeraCrypt quotes a path that has a space, and APFS adds a disk of its own.
    name = f"nbkp-test-{secrets.token_hex(4)}"
    image = tmp_path / f"my {name}.hc"
    try:
        _veracrypt_volume(image, name, newfs="newfs_apfs", pim=1)
        mount = VeraCryptMountConfig(image=str(image), passphrase_id="test", pim=1)
        volume = ClosedVolume(name, mount)

        with managed_mount(volume.config(), {}, lambda _: _PASSPHRASE) as (mounted, _):
            assert mounted.volumes["secret"].path == f"/Volumes/{name}"
            assert _state(volume.status()) == (True, True, True)

        assert _state(volume.status()) == (True, False, False)
    finally:
        _close(image)
