"""
The macOS mount engines, on real images and volumes, encrypted or not.

macOS makes both without root. An APFS volume lives in an image too, as no
test may need a drive. The tests of VeraCrypt are skipped where it is not
installed.
"""

import fcntl
import plistlib
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import SecretStr

from nbkp.config import (
    LOCAL_HOST_SLUG,
    ApfsMountConfig,
    Config,
    CredentialId,
    DiskImageMountConfig,
    LocalVolume,
    VeraCryptMountConfig,
    VolumeSlug,
)
from nbkp.disks.attached import attached_disks, hosts_to_list, with_hosts_as_volumes
from nbkp.disks.check import check_drives
from nbkp.disks.compacting import compact_images, find_compact_targets
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.session import managed_mount
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.capabilities import MountCapabilities
from nbkp.mountengine.comparison import CheckOutcome, DriveField
from nbkp.mountengine.readings import read_until
from nbkp.mountengine.restore import KeepReason
from nbkp.mountengine.results import CompactFailureKind, MountFailureKind, MountResult
from nbkp.mountengine.veracrypt.checks import VERACRYPT

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")

_PASSPHRASE = "a passphrase, with spaces"


def _run(*cmd: str, passphrase: str = _PASSPHRASE) -> str:
    completed = subprocess.run(
        cmd,
        input=passphrase,
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        completed.check_returncode()
    except subprocess.CalledProcessError as error:
        # Python's message leaves out what the command said.
        error.add_note(f"stdout: {completed.stdout}\nstderr: {completed.stderr}")
        raise
    return completed.stdout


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


def _open_veracrypt_volumes() -> str:
    # It fails when none is open. Tests that run beside this one can have theirs.
    try:
        return _veracrypt("--list")
    except subprocess.CalledProcessError:
        return ""


def _close_veracrypt(image: Path) -> None:
    # It fails while the volume is mounted, and when it is not open.
    with suppress(subprocess.CalledProcessError):
        for listed in _veracrypt("--list").splitlines():
            if str(image) in listed:
                # It has none once its drive was pulled out.
                for device in (p for p in listed.split() if p.startswith("/dev/")):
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
                mount = DiskImageMountConfig(image=str(image), passphrase_id="outer")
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


def _no_passphrase(passphrase_id: str) -> SecretStr:
    raise AssertionError(passphrase_id)


def _mount(config: Config, passphrase: str = _PASSPHRASE) -> MountResult:
    [result] = mount_volumes(config, {}, lambda _: SecretStr(passphrase))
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
    [check] = check_drives(config, {})
    assert DriveField.ENCRYPTION in {field.field for field in check.fields}
    assert {field.outcome for field in check.fields} == {CheckOutcome.OK}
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

    with managed_mount(config, {}, lambda _: SecretStr(_PASSPHRASE)):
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
        path = mounted.volumes[VolumeSlug("secret")].path
        assert path == f"/Volumes/{plain_image.name}"
        (Path(path) / "file").write_text("content")
        assert _state(plain_image.status()) == (True, None, True)

    assert plain_image.status().attached is False


# The config refuses a passphrase for the other kind.
@pytest.mark.parametrize("plain_image", ["sparsebundle", "dmg"], indirect=True)
def test_an_image_that_should_be_encrypted_and_is_not(
    plain_image: ClosedVolume,
) -> None:
    """MacOS attaches it all the same, and says nothing of the passphrase."""
    mount = plain_image.mount.model_copy(update={"passphrase_id": "test"})
    config = ClosedVolume(plain_image.name, mount).config()

    with managed_mount(config, {}, lambda _: SecretStr(_PASSPHRASE)):
        [check] = check_drives(config, {})

    wrong = [f.field for f in check.fields if f.outcome is not CheckOutcome.OK]
    assert wrong == [DriveField.ENCRYPTION]


def _attached_state(volume: ClosedVolume) -> tuple[bool | None, bool | None]:
    """Return whether *volume* is attached and mounted, once macOS lists it."""
    status = read_until(
        volume.status,
        # macOS can leave out an image that is attached, though not for long.
        lambda status: status.attached is True,
        attempts=5,
        delay_s=0.5,
        sleep=time.sleep,
    )
    return status.attached, status.mounted


def test_an_unencrypted_image_found_attached_is_left_attached(
    plain_image: ClosedVolume,
) -> None:
    assert isinstance(plain_image.mount, DiskImageMountConfig)
    _run("diskutil", "image", "attach", "--noMount", plain_image.mount.image)
    assert _attached_state(plain_image) == (True, False)

    with managed_mount(plain_image.config(), {}, _no_passphrase):
        assert plain_image.status().mounted is True

    assert _attached_state(plain_image) == (True, False)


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


# VeraCrypt volumes always have one.
@pytest.mark.parametrize("encrypted", ["sparsebundle", "dmg", "apfs"], indirect=True)
def test_an_encrypted_volume_without_a_passphrase_id_opens_no_dialog(
    encrypted: ClosedVolume,
) -> None:
    # A dialog would hold the command until its time limit, and so the test.
    mount = encrypted.mount.model_copy(update={"passphrase_id": None})
    volume = ClosedVolume(encrypted.name, mount)

    result = _mount(volume.config())

    assert result.failure_reason == MountFailureKind.PASSPHRASE_ID_MISSING
    assert _state(encrypted.status()) == (True, False, False)


def _devices(image: Path) -> list[str]:
    listed = plistlib.loads(_run("hdiutil", "info", "-plist").encode())
    return [
        entity["dev-entry"]
        for attached in listed["images"]
        if Path(attached["image-path"]).resolve() == image.resolve()
        for entity in attached["system-entities"]
    ]


def _attached_devices(image: Path) -> list[str]:
    """Return the devices of an image just attached, once macOS lists them."""
    # Under load, it can take a moment after `diskutil image attach` returned.
    devices = read_until(
        lambda: _devices(image),
        bool,
        attempts=20,
        delay_s=0.25,
        sleep=time.sleep,
    )
    assert devices, f"{image} was attached, and has no device"
    return devices


def _info(device: str) -> dict[str, object]:
    # It describes an error in a property list too.
    described = subprocess.run(
        ["diskutil", "info", "-plist", device],
        capture_output=True,
        check=False,
    )
    return dict(plistlib.loads(described.stdout))


def _uuids(devices: list[str]) -> dict[VolumeSlug, str]:
    """Return the UUIDs of the volumes among *devices*, by name, their slug here."""
    return {
        VolumeSlug(str(info["VolumeName"])): str(info["VolumeUUID"])
        for info in map(_info, devices)
        if "VolumeUUID" in info
    }


def _partition(disk: str, *names: str) -> None:
    """Give *disk* an HFS+ volume and an exFAT one, and leave neither mounted."""
    hfs, exfat = names
    # The UUID of an exFAT volume comes from the time it is formatted. Tests that format
    # one in the same second would get the same, and mount that of another.
    with (Path(tempfile.gettempdir()) / "nbkp-tests-exfat.lock").open("w") as turn:
        fcntl.flock(turn, fcntl.LOCK_EX)
        time.sleep(1)
        _run(
            *("diskutil", "partitionDisk", disk, "GPT"),
            *("JHFS+", hfs, "50%", "ExFAT", exfat, "50%"),
        )
    _run("diskutil", "unmountDisk", disk)


def _size(image: Path) -> int:
    return sum(f.stat().st_blocks * 512 for f in image.rglob("*"))


def test_a_sparse_bundle_shrinks_before_it_is_mounted(tmp_path: Path) -> None:
    name = f"nbkp-test-{secrets.token_hex(4)}"
    image = _sparse_bundle(tmp_path, name)
    mount = DiskImageMountConfig(image=str(image), passphrase_id="outer")
    config = ClosedVolume(name, mount).config()
    targets = find_compact_targets(config)
    big = Path(f"/Volumes/{name}/big")
    try:
        with managed_mount(config, {}, _passphrase_of):
            big.write_bytes(secrets.token_bytes(100_000_000))
            Path(f"/Volumes/{name}/kept").write_text("kept", encoding="utf-8")
        full = _size(image)
        with managed_mount(config, {}, _passphrase_of):
            big.unlink()
            # Of the image in use, which must stay as it is.
            [refused] = compact_images(
                targets,
                _passphrase_of,
                on_start=lambda _: None,
                on_end=lambda _: None,
            )
        assert refused.result.failure_reason is CompactFailureKind.ATTACHED
        assert _size(image) > full * 0.9

        [mounted] = mount_volumes(config, {}, _passphrase_of)

        assert mounted.success, mounted
        kept = Path(f"/Volumes/{name}/kept").read_text(encoding="utf-8")
        assert kept == "kept"
        if mounted.compaction is not None and mounted.compaction.success:
            # How much of it depends on where APFS had put the file.
            assert _size(image) < full
        else:
            pytest.skip(f"not compacted: {mounted.compaction}")
    finally:
        _eject(image)


@dataclass(frozen=True)
class SharedImage:
    """An image with several volumes, and the nbkp volume of each."""

    image: Path
    uuids: dict[VolumeSlug, str]
    keys: dict[VolumeSlug, dict[str, str]]
    """What else the mount config of each needs, by name."""

    def config(self, *names: VolumeSlug, **keys: str) -> Config:
        return Config(
            volumes={
                name: LocalVolume(
                    slug=name,
                    mount=DiskImageMountConfig.model_validate(
                        {
                            "image": str(self.image),
                            "volume-uuid": self.uuids[name],
                            **self.keys.get(name, {}),
                            **keys,
                        },
                    ),
                )
                for name in names or self.uuids
            },
        )

    def states(self) -> dict[VolumeSlug, tuple[bool | None, bool | None, bool | None]]:
        config = self.config()
        return {
            slug: (status.attached, status.unlocked, status.mounted)
            for slug, volume in config.volumes.items()
            if volume.mount is not None
            and (status := check_mount_status(volume, volume.mount, {}))
        }


# macOS handles disks one command at a time, so each test here slows the others down.
_ONLY_PLAIN = pytest.mark.parametrize("partitioned", ["plain"], indirect=True)
_ONLY_ENCRYPTED = pytest.mark.parametrize("nested", ["encrypted"], indirect=True)

_PASSPHRASES = {"outer": _PASSPHRASE, "inner": "the one of the volume"}


def _passphrase_of(id_: CredentialId) -> SecretStr:
    return SecretStr(_PASSPHRASES[id_])


@pytest.fixture(params=["plain", "encrypted"])
def partitioned(
    request: pytest.FixtureRequest,
    tmp_path: Path,
) -> Iterator[SharedImage]:
    names = [VolumeSlug(f"nt{secrets.token_hex(3)}{kind}") for kind in ("hfs", "fat")]
    image = tmp_path / "partitioned.dmg"
    encrypted = request.param == "encrypted"
    try:
        _run(
            *("hdiutil", "create", "-quiet", "-size", "60m", "-layout", "NONE"),
            *(("-encryption", "AES-256", "-stdinpass") if encrypted else ()),
            str(image),
        )
        attach = ("diskutil", "image", "attach", "--stdinpassphrase", "--noMount")
        _run(*attach, str(image))
        _partition(_attached_devices(image)[0], *names)
        uuids = _uuids(_devices(image))
        _eject(image)
        outer = {"passphrase-id": "outer"} if encrypted else {}
        yield SharedImage(image, uuids, dict.fromkeys(uuids, outer))
    finally:
        _eject(image)


def test_volumes_that_share_an_image(partitioned: SharedImage) -> None:
    config = partitioned.config()

    with managed_mount(config, {}, _passphrase_of) as (mounted, seen):
        for name in partitioned.uuids:
            assert mounted.volumes[name].path == f"/Volumes/{name}", seen
            Path(f"/Volumes/{name}/file").write_text(name, encoding="utf-8")
        assert all(mounted for _, _, mounted in partitioned.states().values())

    assert _devices(partitioned.image) == []


@_ONLY_PLAIN
def test_unmounting_one_of_an_image_leaves_the_other(partitioned: SharedImage) -> None:
    first, second = partitioned.uuids
    config = partitioned.config()
    for result in mount_volumes(config, {}, _passphrase_of):
        assert result.success, result

    [ended] = umount_volumes(config, {}, names=[first])

    assert ended.kept is KeepReason.IMAGE_IN_USE
    states = partitioned.states()
    assert (states[first][2], states[second][2]) == (False, True)
    [ended] = umount_volumes(config, {}, names=[second])
    assert ended.success, ended
    assert _devices(partitioned.image) == []


@_ONLY_PLAIN
def test_an_image_with_several_volumes_needs_a_uuid(partitioned: SharedImage) -> None:
    name = next(iter(partitioned.uuids))
    mount = {"image": str(partitioned.image), **partitioned.keys[name]}
    volume = ClosedVolume(name, DiskImageMountConfig.model_validate(mount))

    with managed_mount(volume.config(), {}, _passphrase_of) as (_, seen):
        [observed] = seen.values()

    assert observed.mount_failure_reason is MountFailureKind.VOLUME_UUID_MISSING
    assert _devices(partitioned.image) == []


@_ONLY_PLAIN
def test_a_uuid_that_the_image_does_not_hold(partitioned: SharedImage) -> None:
    name = next(iter(partitioned.uuids))
    config = partitioned.config(name, **{"volume-uuid": str(uuid4())})

    with managed_mount(config, {}, _passphrase_of) as (_, seen):
        [observed] = seen.values()

    assert observed.mount_failure_reason is MountFailureKind.IMAGE_MISMATCH
    assert _devices(partitioned.image) == []


def test_an_image_with_an_efi_partition_needs_no_uuid(tmp_path: Path) -> None:
    name = f"nbkp-test-{secrets.token_hex(4)}"
    image = tmp_path / f"{name}.sparsebundle"
    # hdiutil formats an EFI partition in an image this large, and diskutil adds none.
    _run(
        *("hdiutil", "create", "-quiet", "-type", "SPARSEBUNDLE", "-size", "3g"),
        *("-fs", "APFS", "-volname", name, str(image)),
    )
    volume = ClosedVolume(name, DiskImageMountConfig(image=str(image)))
    try:
        with managed_mount(volume.config(), {}, _passphrase_of) as (mounted, seen):
            [mounted_volume] = mounted.volumes.values()
            assert mounted_volume.path == f"/Volumes/{name}", seen
    finally:
        _eject(image)


@pytest.fixture(params=["plain", "encrypted"])
def nested(
    request: pytest.FixtureRequest,
    tmp_path: Path,
) -> Iterator[SharedImage]:
    """Return an image of a plain APFS volume and an encrypted one."""
    open_name, secret = (
        VolumeSlug(f"nbkp-test-{secrets.token_hex(4)}") for _ in range(2)
    )
    image = tmp_path / "nested.sparsebundle"
    encrypted = request.param == "encrypted"
    try:
        _run(
            *("diskutil", "image", "create", "blank"),
            *(("--encrypt", "--stdinpassphrase") if encrypted else ()),
            *("--size", "3g", "--volumeName", open_name, "--fs", "APFS", str(image)),
        )
        attach = ("diskutil", "image", "attach", "--stdinpassphrase", "--noMount")
        _run(*attach, str(image))
        [volume] = [d for d in _attached_devices(image) if "VolumeUUID" in _info(d)]
        _run(
            *("diskutil", "apfs", "addVolume", volume.rpartition("s")[0], "APFS"),
            *(secret, "-stdinpassphrase", "-nomount"),
            passphrase=_PASSPHRASES["inner"],
        )
        uuids = _uuids(_devices(image))
        _eject(image)
        outer = {"passphrase-id": "outer"} if encrypted else {}
        yield SharedImage(
            image,
            uuids,
            {open_name: outer, secret: {**outer, "volume-passphrase-id": "inner"}},
        )
    finally:
        _eject(image)


def _secret(nested: SharedImage) -> VolumeSlug:
    [name] = [n for n, keys in nested.keys.items() if "volume-passphrase-id" in keys]
    return name


def test_an_encrypted_volume_in_an_image(nested: SharedImage) -> None:
    secret = _secret(nested)
    config = nested.config(secret)
    assert nested.states()[secret] == (False, False, False)

    with managed_mount(config, {}, _passphrase_of) as (mounted, _):
        assert mounted.volumes[secret].path == f"/Volumes/{secret}"
        Path(f"/Volumes/{secret}/file").write_text("content", encoding="utf-8")
        assert nested.states()[secret] == (True, True, True)

    assert nested.states()[secret] == (False, False, False)


def test_an_encrypted_volume_beside_another_in_an_image(nested: SharedImage) -> None:
    config = nested.config()

    with managed_mount(config, {}, _passphrase_of):
        assert all(mounted for _, _, mounted in nested.states().values())

    assert _devices(nested.image) == []


@_ONLY_ENCRYPTED
def test_a_wrong_passphrase_of_a_volume_in_an_image(nested: SharedImage) -> None:
    config = nested.config(_secret(nested))
    wrong = {**_PASSPHRASES, "inner": "wrong"}

    with managed_mount(config, {}, lambda id_: SecretStr(wrong[id_])) as (_, seen):
        [observed] = seen.values()

    assert observed.mount_failure_reason is MountFailureKind.UNLOCK_FAILED
    assert _devices(nested.image) == []


@_ONLY_ENCRYPTED
def test_an_encrypted_volume_in_an_image_whose_config_names_no_passphrase(
    nested: SharedImage,
) -> None:
    secret = _secret(nested)
    keys = {k: v for k, v in nested.keys[secret].items() if k == "passphrase-id"}
    config = SharedImage(nested.image, nested.uuids, {secret: keys}).config(secret)

    with managed_mount(config, {}, _passphrase_of) as (_, seen):
        [observed] = seen.values()

    assert observed.mount_failure_reason is MountFailureKind.PASSPHRASE_ID_MISSING
    assert _devices(nested.image) == []


@_ONLY_PLAIN
def test_volumes_that_share_a_drive(partitioned: SharedImage) -> None:
    """The apfs engine finds each by its UUID, whatever else the drive holds."""
    attach = ("diskutil", "image", "attach", "--stdinpassphrase", "--noMount")
    _run(*attach, str(partitioned.image))
    first, second = partitioned.uuids
    config = Config(
        volumes={
            name: LocalVolume(slug=name, mount=ApfsMountConfig(volume_uuid=uuid))
            for name, uuid in partitioned.uuids.items()
        },
    )

    for result in mount_volumes(config, {}, _no_passphrase):
        assert result.success, result
        assert result.effective_path == f"/Volumes/{result.volume_slug}"
    [ended] = umount_volumes(config, {}, names=[first])

    assert ended.success, ended
    assert not Path(f"/Volumes/{first}").exists()
    assert Path(f"/Volumes/{second}").is_mount()


def test_volumes_that_share_a_veracrypt_volume(tmp_path: Path) -> None:
    image = tmp_path / "shared.hc"
    names = [VolumeSlug(f"nt{secrets.token_hex(3)}{kind}") for kind in ("hfs", "fat")]
    try:
        _veracrypt_volume(image, names[0])
        options = ["--stdin", "--pim=0", "--keyfiles=", "--filesystem=none"]
        _veracrypt(*options, "--protect-hidden=no", "--mount", str(image))
        [listed] = [x for x in _veracrypt("--list").splitlines() if str(image) in x]
        disk = next(p for p in listed.split() if p.startswith("/dev/"))
        _partition(disk, *names)
        number = disk.removeprefix("/dev/")
        uuids = _uuids([f"/dev/{number}s{n}" for n in range(1, 4)])
        _veracrypt("--dismount", str(image))
        config = Config(
            volumes={
                name: LocalVolume(
                    slug=name,
                    mount=VeraCryptMountConfig(
                        image=str(image),
                        passphrase_id="outer",
                        volume_uuid=uuids[name],
                    ),
                )
                for name in names
            },
        )

        with managed_mount(config, {}, _passphrase_of) as (mounted, _):
            for name in names:
                assert mounted.volumes[name].path == f"/Volumes/{name}"

        assert not any(str(image) in line for line in _open_veracrypt_volumes())
    finally:
        _close(image)


def _open_veracrypt_volumes() -> list[str]:
    # It fails when none is open.
    try:
        return _veracrypt("--list").splitlines()
    except subprocess.CalledProcessError:
        return []


def test_opens_a_veracrypt_volume_with_a_pim_that_holds_apfs(tmp_path: Path) -> None:
    # VeraCrypt quotes a path that has a space, and APFS adds a disk of its own.
    name = f"nbkp-test-{secrets.token_hex(4)}"
    image = tmp_path / f"my {name}.hc"
    try:
        _veracrypt_volume(image, name, newfs="newfs_apfs", pim=1)
        mount = VeraCryptMountConfig(image=str(image), passphrase_id="test", pim=1)
        volume = ClosedVolume(name, mount)

        with managed_mount(volume.config(), {}, lambda _: SecretStr(_PASSPHRASE)) as (
            mounted,
            _,
        ):
            assert mounted.volumes[VolumeSlug("secret")].path == f"/Volumes/{name}"
            assert _state(volume.status()) == (True, True, True)

        assert _state(volume.status()) == (True, False, False)
    finally:
        _close(image)


def test_the_disks_of_this_mac_are_listed_without_its_images(tmp_path: Path) -> None:
    image = _sparse_bundle(tmp_path, "nbkp-test-list", encrypted=False)
    engines = hosts_to_list(Config(), platform=sys.platform)
    hosts = with_hosts_as_volumes(Config(), engines)
    try:
        _run("diskutil", "image", "attach", "--noMount", str(image))
        attached = _attached_disks(image)

        [host] = attached_disks(hosts, engines, {})
    finally:
        _eject(image)

    assert host.names == (LOCAL_HOST_SLUG,)
    assert host.problem is None
    assert any(disk.holds_system for disk in host.disks)
    assert attached
    assert {disk.device.path for disk in host.disks}.isdisjoint(attached)


@dataclass(frozen=True)
class _Drive:
    """A drive to pull out: a disk image, whose disk goes as that of a drive does."""

    image: Path
    path: Path

    def plug_in(self) -> None:
        attach = ("diskutil", "image", "attach", "--mountOptions", "nobrowse")
        _run(*attach, str(self.image))

    def pull_out(self) -> None:
        # On a busy Mac, one attempt can leave the drive there.
        for _ in range(20):
            # What is open on the drive keeps it busy, so eject would refuse.
            for disk in _attached_disks(self.image):
                _run("hdiutil", "detach", "-force", disk)
            if not self.path.is_mount() and not _attached_disks(self.image):
                return
            time.sleep(0.5)
        message = f"{self.path} is still there after it was detached"
        raise AssertionError(message)


@pytest.fixture
def drive(tmp_path: Path) -> Iterator[_Drive]:
    name = f"nbkp-test-{secrets.token_hex(4)}"
    image = _sparse_bundle(tmp_path, name, encrypted=False)
    drive = _Drive(image, Path("/Volumes") / name)
    try:
        drive.plug_in()
        yield drive
    finally:
        drive.pull_out()


@pytest.fixture(params=["sparsebundle", "dmg", "veracrypt"])
def on_drive(request: pytest.FixtureRequest, drive: _Drive) -> Iterator[ClosedVolume]:
    """Return a volume in an image on the drive."""
    name = f"nbkp-test-{secrets.token_hex(4)}"
    image = drive.path / f"{name}.{request.param}"
    try:
        match request.param:
            case "veracrypt":
                _veracrypt_volume(image, name)
                mount = VeraCryptMountConfig(image=str(image), passphrase_id="test")
            case kind:
                create = _dmg if kind == "dmg" else _sparse_bundle
                image = create(drive.path, name)
                mount = DiskImageMountConfig(image=str(image), passphrase_id="test")
        yield ClosedVolume(name, mount)
    finally:
        _close_veracrypt(image) if request.param == "veracrypt" else _eject(image)


def _umount_and_check(volume: ClosedVolume) -> None:
    assert not isinstance(volume.mount, ApfsMountConfig)
    [umounted] = umount_volumes(volume.config(), {})
    assert umounted.success, umounted
    assert not (Path("/Volumes") / volume.name).exists()
    assert _attached_disks(Path(volume.mount.image)) == []
    if isinstance(volume.mount, VeraCryptMountConfig):
        assert volume.mount.image not in _open_veracrypt_volumes()


def test_an_image_whose_drive_was_pulled_out_is_closed(
    drive: _Drive,
    on_drive: ClosedVolume,
) -> None:
    assert _mount(on_drive.config()).success

    drive.pull_out()

    result = _mount(on_drive.config())
    assert result.failure_reason is MountFailureKind.DEVICE_NOT_PRESENT
    _umount_and_check(on_drive)


def test_an_image_whose_drive_was_pulled_out_and_is_back_is_not_used(
    drive: _Drive,
    on_drive: ClosedVolume,
) -> None:
    assert _mount(on_drive.config()).success

    drive.pull_out()
    drive.plug_in()

    result = _mount(on_drive.config())
    # Unless macOS closed it by itself: it is then mounted anew.
    if not result.success:
        assert result.failure_reason is MountFailureKind.IMAGE_LEFT_OPEN, result
        _umount_and_check(on_drive)
        result = _mount(on_drive.config())
        assert result.success, result
    assert result.effective_path is not None
    (Path(result.effective_path) / "written").write_text("kept")
    _umount_and_check(on_drive)

    again = _mount(on_drive.config())
    assert again.effective_path is not None
    assert (Path(again.effective_path) / "written").read_text() == "kept"
    _umount_and_check(on_drive)


def test_an_image_in_an_image_mounts_after_it(tmp_path: Path) -> None:
    """None has a path, so only mounting the outer one tells where the inner one is."""
    outer, inner = (VolumeSlug(f"nbkp-test-{secrets.token_hex(4)}") for _ in range(2))
    outer_image = _sparse_bundle(tmp_path, outer, encrypted=False)
    images = {outer: outer_image}
    try:
        _run(
            "diskutil",
            "image",
            "attach",
            "--mountOptions",
            "nobrowse",
            str(outer_image),
        )
        images[inner] = _sparse_bundle(Path("/Volumes") / outer, inner, encrypted=False)
        _eject(outer_image)
        config = Config(
            volumes={
                slug: LocalVolume(
                    slug=slug,
                    mount=DiskImageMountConfig(image=str(images[slug])),
                )
                for slug in (inner, outer)
            },
        )
        seen: list[str] = []
        with managed_mount(
            config,
            {},
            _passphrase_of,
            on_mount_end=lambda slug, r: seen.append(f"{slug} {r.success}"),
            on_umount_end=lambda slug, r: seen.append(f"{slug} {r.success}"),
        ):
            pass
        assert seen == [f"{slug} True" for slug in (outer, inner, inner, outer)]
    finally:
        for image in reversed(images.values()):
            _eject(image)
