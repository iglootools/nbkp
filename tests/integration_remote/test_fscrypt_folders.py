"""
Integration tests: folders that fscrypt encrypts, which nbkp unlocks over SSH.

The script of ``disks create-script`` creates each of them, on a disk image that has a
filesystem of its own.
"""

import shlex
import uuid
from collections.abc import Generator
from dataclasses import replace

import pytest
from pydantic import SecretStr

from nbkp.config import FscryptMountConfig, RemoteVolume, SshEndpoint, VolumeSlug
from nbkp.disks.creation import CreationKind
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.output import mount_failure_detail, umount_failure_detail
from nbkp.disks.session import managed_mount
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.folder_create import FSCRYPT_KERNEL_FEATURE
from nbkp.mountengine.fscrypt.engine import fscrypt_engine
from nbkp.mountengine.restore import UmountGoal
from nbkp.mountengine.results import (
    MountFailureKind,
    MountResult,
    UmountFailureKind,
    UmountResult,
)
from nbkp.remote.dispatch import run_on_volume
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.throwaway import run_as_root
from tests._runtime import Capability
from tests._storage_fixtures import ssh_exec, ssh_run
from tests._storage_fixtures.layouts import create_image_file
from tests.integration_remote.encrypted_folders import (
    EncryptedFolder,
    answer_passphrase,
)

pytestmark = pytest.mark.needs(Capability.THROWAWAY_DISKS, Capability.REMOTE_FSCRYPT)

# fscrypt otherwise measures the host for seconds, to make each passphrase take 1 s.
_CHEAP_SETUP = "fscrypt setup --quiet --time=1ms"


def _on_image(
    endpoint: SshEndpoint,
    image: str,
    filesystem: str,
    size: str,
) -> Generator[EncryptedFolder]:
    """Yield a folder to create on a new image, which is mounted for the test."""
    drive = {"filesystem": filesystem, "size": size}
    outer = create_image_file(
        endpoint,
        image,
        {"outer": {"device_uuid": str(uuid.uuid4()), "drive": drive}},
    )
    try:
        with managed_mount(
            outer,
            resolve_all_endpoints(outer),
            answer_passphrase,
        ) as found:
            around = found[0].volumes[VolumeSlug("outer")].path
            folder = EncryptedFolder(
                endpoint,
                FscryptMountConfig(on_volume="outer", passphrase_id="docs"),
                f"{around}/it's new, yes",
                tuple(v for v in outer.volumes.values() if isinstance(v, RemoteVolume)),
            )
            yield folder
            _close(folder)
    finally:
        ssh_run(endpoint, ["rm", "-f", image])


def _close(folder: EncryptedFolder) -> UmountResult:
    """Lock the folder alone, without the seconds between the attempts."""
    assert isinstance(folder.mount, FscryptMountConfig)
    return replace(fscrypt_engine(folder.mount), sleep=lambda _: None).umount(
        folder.volume,
        resolve_all_endpoints(folder.config),
        goal=UmountGoal(unmount=True, lock=True, detach=False),
        run=run_on_volume,
    )


@pytest.fixture
def folder(
    storage_endpoint: SshEndpoint,
    image_prefix: str,
) -> Generator[EncryptedFolder]:
    """Return a folder that is still to be created, on an ext4 of its own."""
    done = run_as_root(storage_endpoint, f"umask 022; {_CHEAP_SETUP} --force")
    assert done.returncode == 0, done.stderr
    image = f"{image_prefix}{uuid.uuid4().hex}.img"
    yield from _on_image(storage_endpoint, image, "ext4", "40MiB")


@pytest.fixture
def created(folder: EncryptedFolder) -> EncryptedFolder:
    """Return a folder that the script created."""
    code, said = folder.run(folder.script())
    assert code == 0, said
    return folder


def test_a_folder_is_created_used_and_locked(folder: EncryptedFolder) -> None:
    assert folder.kind() is CreationKind.READY
    script = folder.script()

    code, said = folder.run(script)

    assert code == 0, said
    assert folder.kind() is CreationKind.EXISTS
    assert folder.is_open() is False
    end = folder.back_up()
    assert end.success, umount_failure_detail(end)
    assert folder.is_open() is False
    # Neither the names nor the content can be read.
    held = shlex.quote(folder.path)
    names = ssh_exec(folder.endpoint, f"ls -A {held}").stdout.split()
    assert len(names) == 2
    assert not {"file", "linked"} & set(names)
    assert run_as_root(folder.endpoint, f"cat {held}/*").returncode != 0
    # Again: it asks nothing, and changes nothing.
    done = run_as_root(folder.endpoint, script)
    assert done.returncode == 0, done.stderr
    assert "already there" in done.stdout
    assert folder.back_up().success


def test_fscrypt_is_set_up_when_it_never_was(folder: EncryptedFolder) -> None:
    script = folder.script()
    setup = "            fscrypt setup --quiet\n"
    assert script.count(setup) == 1
    run_as_root(folder.endpoint, "rm /etc/fscrypt.conf")

    code, said = folder.run(script.replace(setup, f"            {_CHEAP_SETUP}\n"))

    assert code == 0, said
    assert folder.back_up().success


def test_only_the_backup_user_can_read_it(created: EncryptedFolder) -> None:
    result = ssh_run(created.endpoint, ["stat", "--format=%U %a", created.path])
    assert result.stdout == "testuser 700\n"


def test_a_second_folder_goes_on_the_same_filesystem(created: EncryptedFolder) -> None:
    second = replace(created, path=f"{created.path} too")

    code, said = second.run(second.script())

    assert code == 0, said
    assert second.back_up().success
    assert created.back_up().success


def test_a_script_that_was_stopped_can_run_again(folder: EncryptedFolder) -> None:
    """Stopped just before the folder is encrypted."""
    script = folder.script()
    before, last, after = script.partition("    # No other may have")
    assert last

    code, said = folder.run(f"{before}    stop stopped\n{last}{after}")

    assert (code, "stopped" in said) == (1, True), said
    assert folder.kind() is CreationKind.READY
    code, said = folder.run(script)
    assert code == 0, said
    assert folder.back_up().success


def test_files_that_are_there_are_left_alone(folder: EncryptedFolder) -> None:
    script = folder.script()
    held = shlex.quote(folder.path)
    run_as_root(folder.endpoint, f"mkdir {held} && touch {held}/mine")

    assert folder.kind() is CreationKind.NOT_EMPTY
    code, said = folder.run(script)

    assert code == 1
    assert "holds files already" in said
    assert ssh_run(folder.endpoint, ["ls", "-A", folder.path]).stdout == "mine\n"


def test_a_filesystem_set_up_for_root_only_is_refused(folder: EncryptedFolder) -> None:
    around = shlex.quote(folder.path.rpartition("/")[0])
    script = folder.script()
    set_up = (
        f"device=$(findmnt --noheadings --output SOURCE --target {around})\n"
        f'tune2fs -O encrypt "$device" && fscrypt setup {around} --quiet'
    )
    done = run_as_root(folder.endpoint, set_up)
    assert done.returncode == 0, done.stderr

    code, said = folder.run(script)

    assert code == 1
    assert "for root only, and testuser is to use it" in said


def test_a_kernel_that_cannot_encrypt_is_refused(folder: EncryptedFolder) -> None:
    """Before anything is changed, as in WSL2."""
    script = folder.script()
    assert script.count(FSCRYPT_KERNEL_FEATURE) == 1

    code, said = folder.run(script.replace(FSCRYPT_KERNEL_FEATURE, "/nowhere"))

    assert code == 1
    assert "the kernel of this host cannot encrypt folders of ext4" in said
    assert "Passphrase" not in said
    assert folder.kind() is CreationKind.READY


def test_another_filesystem_is_refused(
    storage_endpoint: SshEndpoint,
    image_prefix: str,
) -> None:
    image = f"{image_prefix}{uuid.uuid4().hex}.img"
    for folder in _on_image(storage_endpoint, image, "btrfs", "120MiB"):
        assert folder.kind() is CreationKind.INCOMPLETE


def test_a_wrong_passphrase_opens_nothing(created: EncryptedFolder) -> None:
    result = _open(created, "another")

    assert result.failure_reason is MountFailureKind.UNLOCK_FAILED
    assert created.is_open() is False


def _open(folder: EncryptedFolder, passphrase: str | None = None) -> MountResult:
    results = mount_volumes(
        folder.config,
        resolve_all_endpoints(folder.config),
        answer_passphrase if passphrase is None else lambda _: SecretStr(passphrase),
    )
    # The image it is on comes first.
    return results[-1]


def test_one_that_was_open_stays_open(created: EncryptedFolder) -> None:
    first = _open(created)
    assert first.success, mount_failure_detail(first)

    assert created.back_up().success

    assert created.is_open() is True
    assert _close(created).success
    assert created.is_open() is False


def test_one_in_use_is_locked_in_part_then_whole(created: EncryptedFolder) -> None:
    assert _open(created).success
    ssh_exec(
        created.endpoint,
        f"cd {shlex.quote(created.path)} && echo held >held && exec <held"
        " >/dev/null 2>&1; sleep 60 & echo $! >/tmp/nbkp-holds-fscrypt",
    )

    result = _close(created)

    assert result.failure_reason is UmountFailureKind.UNMOUNT_FAILED
    # What is open can still be read, and nothing else can.
    caps = check_mount_status(
        created.volume,
        created.mount,
        resolve_all_endpoints(created.config),
    )
    assert (caps.unlocked, caps.mounted) == (True, False)
    # It can be used again meanwhile.
    assert _open(created).success
    assert created.is_open() is True
    assert not _close(created).success
    ssh_exec(created.endpoint, 'kill "$(cat /tmp/nbkp-holds-fscrypt)"')
    assert _close(created).success
    assert created.is_open() is False


def test_a_folder_that_is_not_encrypted_is_not_used(created: EncryptedFolder) -> None:
    ordinary = replace(created, path=f"{created.path} plain")
    ssh_run(ordinary.endpoint, ["mkdir", ordinary.path])
    assert _open(ordinary).failure_reason is MountFailureKind.DEVICE_NOT_PRESENT


def test_the_image_is_closed_after_the_folder(created: EncryptedFolder) -> None:
    config = created.config
    umount_volumes(config, resolve_all_endpoints(config))

    # Mounts the image, then unlocks the folder, and undoes both.
    assert created.back_up().success

    around = created.path.rpartition("/")[0]
    mounted = ssh_run(created.endpoint, ["findmnt", around], check=False)
    assert mounted.stdout == ""
