"""
The script of `disks create-script` on a Mac.

The tests of the mount engines create their images with it too. These are about what it
creates, and what it leaves alone.
"""

import plistlib
import secrets
import stat
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import VolumeSlug
from nbkp.disks.session import managed_mount
from nbkp.mountengine.macos_create import new_path_of
from nbkp.mountengine.veracrypt.checks import VERACRYPT
from tests.integration_fs.macos.attached import devices_of
from tests.integration_fs.macos.creation import (
    PASSPHRASE,
    MacMount,
    config_of,
    create,
    creation_script,
    new_apfs,
    new_image,
    new_veracrypt,
    run_creation,
    typed,
    uuids_in,
    veracrypt_to_itself,
)

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")


def _run(*cmd: str | Path) -> bytes:
    return subprocess.run(cmd, capture_output=True, check=True).stdout


@pytest.fixture
def name() -> str:
    # Tests run at the same time, and /Volumes is shared by all of them.
    return f"nbkp-test-{secrets.token_hex(4)}"


@pytest.fixture
def drive(tmp_path: Path) -> Iterator[Path]:
    """Return the image of a disk that stands in for a drive, still to be attached."""
    image = tmp_path / "drive.sparsebundle"
    try:
        yield image
    finally:
        for disk in devices_of(image)[:1]:
            _run("diskutil", "eject", disk)


def _plug_in(image: Path) -> str:
    _run("diskutil", "image", "attach", "--noMount", image)
    disk, *_ = devices_of(image)
    return disk.removeprefix("/dev/")


def _blank(image: Path) -> str:
    _run("diskutil", "image", "create", "blank", "--size", "3g", "--fs", "None", image)
    return _plug_in(image)


def _info(path: str) -> dict[str, object]:
    return dict(plistlib.loads(_run("diskutil", "info", "-plist", path)))


# The tests of the mount engines cover the most common ones.
@pytest.mark.parametrize(
    ("file", "filesystem", "encrypted", "found"),
    [
        ("a.dmg", "apfs", True, "apfs"),
        ("a.dmg", "exfat", False, "exfat"),
        ("a.sparsebundle", "hfs+", True, "hfs"),
        ("a.sparseimage", "apfs", False, "apfs"),
        ("a.sparseimage", "exfat", False, "exfat"),
        ("a.hc", "exfat", True, "exfat"),
    ],
)
def test_creates_each_kind_of_image(
    tmp_path: Path,
    file: str,
    filesystem: str,
    found: str,
    *,
    encrypted: bool,
) -> None:
    # Short, as exFAT takes 11 characters. A path with a space has to work too.
    label = VolumeSlug(f"nt{secrets.token_hex(3)}")
    (tmp_path / "my images").mkdir()
    image = tmp_path / "my images" / file
    if image.suffix == ".hc" and not Path(VERACRYPT).exists():
        pytest.skip("needs VeraCrypt")
    mount: MacMount = (
        new_veracrypt(image, filesystem)
        if image.suffix == ".hc"
        else new_image(image, "40MiB", filesystem, encrypted=encrypted)
    )

    create({label: mount}, *(typed() if encrypted else ()))

    assert [path.name for path in image.parent.iterdir()] == [file]
    # Only its owner may read it, as it holds a backup.
    assert stat.S_IMODE(image.stat().st_mode) & 0o077 == 0
    config = config_of({label: mount})
    with (
        veracrypt_to_itself(needed=image.suffix == ".hc"),
        managed_mount(config, {}, lambda _: SecretStr(PASSPHRASE)) as (mounted, seen),
    ):
        assert mounted.volumes[label].path == f"/Volumes/{label}", seen
        assert _info(f"/Volumes/{label}")["FilesystemType"] == found


@pytest.mark.parametrize("count", [2, 3, 5])
def test_creates_many_small_apfs_volumes(tmp_path: Path, name: str, count: int) -> None:
    """The image is made as large as macOS wants it for that many."""
    image = new_image(tmp_path / "a.sparsebundle", "20MiB")

    uuids = create({f"{name}-{i}": image for i in range(count)})

    assert len(set(uuids.values())) == count


@pytest.mark.parametrize("file", ["a.sparsebundle", "a.sparseimage"])
def test_creates_each_filesystem_in_one_image(tmp_path: Path, file: str) -> None:
    # Large enough for what macOS takes of a disk: EFI, and the end of an HFS+ one. Two
    # are exFAT, which get the same UUID when they are formatted in the same second.
    wanted = {
        "hfs": ("1100MiB", "hfs+"),
        "fat1": ("500MiB", "exfat"),
        "fat2": ("40MiB", "exfat"),
        "apfs1": ("1200MiB", "apfs"),
        "apfs2": ("40MiB", "apfs"),
    }
    unique = secrets.token_hex(3)
    mounts = {
        VolumeSlug(f"{unique}{kind}"): new_image(tmp_path / file, size, filesystem)
        for kind, (size, filesystem) in wanted.items()
    }

    uuids = create(mounts)

    assert len(set(uuids.values())) == len(wanted)
    config = config_of(
        {
            slug: mount.model_copy(update={"volume_uuid": uuids[slug]})
            for slug, mount in mounts.items()
        },
    )
    with managed_mount(config, {}, lambda _: SecretStr(PASSPHRASE)) as (mounted, seen):
        paths = {slug: mounted.volumes[slug].path for slug in mounts}
        assert paths == {slug: f"/Volumes/{slug}" for slug in mounts}, seen
        found = {slug: _info(f"/Volumes/{slug}") for slug in mounts}
    for slug, mount in mounts.items():
        assert mount.drive is not None
        assert found[slug]["FilesystemType"] == mount.drive.filesystem.strip("+")
        # What the APFS volumes share is that of both, less what APFS keeps.
        if mount.drive.filesystem != "apfs":
            size = found[slug]["Size"]
            assert isinstance(size, int)
            assert size >= (mount.drive.size_mib or 0) * 1024 * 1024


def test_leaves_an_image_that_is_there(tmp_path: Path, name: str) -> None:
    image = tmp_path / f"{name}.dmg"
    script = creation_script({name: new_image(image, "20MiB", "hfs+")})
    assert run_creation(script)[0] == 0
    before = image.read_bytes()

    code, said = run_creation(script)

    assert code == 0, said
    assert "already there, left as it is" in said
    assert image.read_bytes() == before


def test_starts_over_what_it_was_stopped_in_the_middle_of(
    tmp_path: Path,
    name: str,
) -> None:
    image = tmp_path / f"{name}.sparsebundle"
    half = Path(new_path_of(str(image)))
    half.mkdir()
    (half / "token").write_text("half")

    create({name: new_image(image, "40MiB")})

    assert [path.name for path in tmp_path.iterdir()] == [image.name]


def test_leaves_nothing_behind_when_it_fails(tmp_path: Path, name: str) -> None:
    image = tmp_path / f"{name}.sparsebundle"
    volumes = dict.fromkeys((f"{name}-1", f"{name}-2"), new_image(image, "20MiB"))
    # Fails once its volumes are created, with the image still attached.
    before, eject, after = creation_script(volumes).rpartition("    eject_image\n")
    assert eject

    code, said = run_creation(f"{before}    false\n{eject}{after}")

    assert f"{name}-1: created." in said
    assert code != 0
    assert list(tmp_path.iterdir()) == []
    assert devices_of(Path(new_path_of(str(image)))) == ()


def test_a_new_disk_that_is_busy_is_waited_for(tmp_path: Path, name: str) -> None:
    """Something else has it open when the script is to eject it."""
    image = tmp_path / f"{name}.sparsebundle"
    volumes = dict.fromkeys((f"{name}-1", f"{name}-2"), new_image(image, "300MiB"))
    before, eject, after = creation_script(volumes).rpartition("    eject_image\n")
    assert eject

    code, said = run_creation(
        f'{before}    sleep 3 <"/dev/${{disk#/dev/}}" & sleep 0.5\n{eject}{after}',
    )

    assert code == 0, said
    assert [path.name for path in tmp_path.iterdir()] == [image.name]


def test_passphrases_that_differ_create_nothing(tmp_path: Path, name: str) -> None:
    image = tmp_path / f"{name}.dmg"
    script = creation_script({name: new_image(image, "20MiB", encrypted=True)})

    code, said = run_creation(script, "one", "another")

    assert code != 0
    assert "the passphrases differ" in said
    assert list(tmp_path.iterdir()) == []


def test_adds_to_a_drive_that_has_an_apfs_container(drive: Path, name: str) -> None:
    disk = _blank(drive)
    first, second = f"{name}-1", f"{name}-2"
    uuids = create({first: new_apfs(encrypted=False)}, disk, first)
    script = creation_script({second: new_apfs(encrypted=True)})

    # It asks for no confirmation, as nothing is erased.
    code, said = run_creation(script, *typed(), disk)
    again, said_again = run_creation(script, *typed(), disk)

    assert (code, again) == (0, 0), said + said_again
    assert "ERASES" not in said
    [uuid] = uuids_in(said).values()
    assert f"left as it is. Its UUID is {uuid}" in said_again
    mounts = {
        VolumeSlug(slug): mount.model_copy(update={"volume_uuid": found})
        for slug, mount, found in (
            (first, new_apfs(encrypted=False), uuids[VolumeSlug(first)]),
            (second, new_apfs(encrypted=True), uuid),
        )
    }
    config = config_of(mounts)
    with managed_mount(config, {}, lambda _: SecretStr(PASSPHRASE)) as (mounted, seen):
        paths = {slug: mounted.volumes[slug].path for slug in mounts}
    assert paths == {slug: f"/Volumes/{slug}" for slug in mounts}, seen


def test_erases_a_drive_that_holds_something_only_when_told(
    drive: Path,
    name: str,
) -> None:
    _run(
        *("hdiutil", "create", "-quiet", "-type", "SPARSEBUNDLE", "-size", "3g"),
        *("-layout", "GPTSPUD", "-fs", "HFS+", "-volname", f"{name}-old", drive),
    )
    disk = _plug_in(drive)
    before = _run("diskutil", "list", "-plist", disk)
    volume = {name: new_apfs(encrypted=False)}
    destroys = creation_script(volume, destroy_data=[name])

    refused, said = run_creation(creation_script(volume), disk, name)
    declined, _ = run_creation(destroys, disk, "no")

    assert (refused != 0, declined != 0) == (True, True)
    assert f"--destroy-data {name}" in said
    assert _run("diskutil", "list", "-plist", disk) == before

    code, said = run_creation(destroys, disk, name)

    assert code == 0, said
    assert VolumeSlug(name) in uuids_in(said)


# The answers come from here and not from this Mac, which has to be safe from the test.
_FAKE_DISKUTIL = """\
#!/bin/sh
echo "$*" >>"$NBKP_TEST_LOG"
case "$*" in
"list external physical") ;;
"info -plist "*) cat "$NBKP_TEST_INFO" ;;
*) exit 1 ;;
esac
"""

_EXTERNAL = {"WholeDisk": True, "Internal": False}


@pytest.mark.parametrize(
    ("answer", "info", "said"),
    [
        ("disk0", {**_EXTERNAL, "Internal": True}, "is inside this Mac"),
        ("disk4s2", {**_EXTERNAL, "WholeDisk": False}, "is not a whole disk"),
        (
            "disk5",
            {**_EXTERNAL, "APFSContainerReference": "disk5"},
            "is an APFS container",
        ),
        ("/Volumes/x", _EXTERNAL, "is not the name of a disk"),
        ("", _EXTERNAL, "is not the name of a disk"),
    ],
)
def test_refuses_a_disk_that_is_no_drive(
    tmp_path: Path,
    name: str,
    answer: str,
    info: dict[str, object],
    said: str,
) -> None:
    script = creation_script({name: new_apfs(encrypted=False)}, destroy_data=[name])
    diskutil, log, answers = (tmp_path / n for n in ("diskutil", "log", "info"))
    diskutil.write_text(_FAKE_DISKUTIL)
    diskutil.chmod(0o755)
    answers.write_bytes(plistlib.dumps(info))
    env = {
        "PATH": f"{tmp_path}:/usr/bin:/bin:/usr/sbin:/sbin",
        "NBKP_TEST_LOG": str(log),
        "NBKP_TEST_INFO": str(answers),
    }

    code, output = run_creation(script, answer, name, env=env)

    assert code != 0
    assert said in output
    commands = log.read_text().splitlines()
    assert all(c.startswith(("list external", "info ")) for c in commands), commands


# It leaves half an image when it fails, and refuses one that is there.
_FAILING_DISKUTIL = """\
#!/bin/sh
for image in "$@"; do :; done
[ ! -e "$image" ] || { echo "$image is there" >&2; exit 1; }
[ "$(cat)" = "$NBKP_TEST_PASSPHRASE" ] || { echo "not the passphrase" >&2; exit 1; }
echo half >"$image"
echo "$*" >>"$NBKP_TEST_LOG"
[ "$(wc -l <"$NBKP_TEST_LOG")" -le "$NBKP_TEST_FAILURES" ] || exit 0
echo "Newly created/modified partition disk not found : disk23" >&2
exit 1
"""


@pytest.mark.parametrize("encrypted", [False, True])
@pytest.mark.parametrize(("failures", "succeeds"), [(2, True), (3, False)])
def test_creates_an_image_again_when_diskutil_fails(
    tmp_path: Path,
    name: str,
    failures: int,
    *,
    succeeds: bool,
    encrypted: bool,
) -> None:
    image = tmp_path / "a.dmg"
    script = creation_script({name: new_image(image, "40MiB", encrypted=encrypted)})
    diskutil, log = tmp_path / "diskutil", tmp_path / "log"
    diskutil.write_text(_FAILING_DISKUTIL)
    diskutil.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}:/usr/bin:/bin:/usr/sbin:/sbin",
        "NBKP_TEST_LOG": str(log),
        "NBKP_TEST_FAILURES": str(failures),
        "NBKP_TEST_PASSPHRASE": PASSPHRASE if encrypted else "",
    }

    code, said = run_creation(script, *(typed() if encrypted else ()), env=env)

    assert (code == 0) is succeeds, said
    assert image.exists() is succeeds
    assert ("partition disk not found" in said) is not succeeds
    assert len(log.read_text().splitlines()) == 3
    assert not Path(new_path_of(str(image))).exists()
