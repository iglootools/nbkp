"""
Integration tests: folders that gocryptfs encrypts, which nbkp opens over SSH.

The script of ``disks create-script`` creates each of them.
"""

import shlex
import uuid
from collections.abc import Generator
from dataclasses import replace

import pytest
from pydantic import SecretStr

from nbkp.config import (
    GocryptfsMountConfig,
    RemoteVolume,
    SshEndpoint,
    VolumeSlug,
)
from nbkp.disks.creation import CreationKind
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.output import mount_failure_detail, umount_failure_detail
from nbkp.disks.session import managed_mount
from nbkp.mountengine.folder_create import NEW_FOLDER_SUFFIX
from nbkp.mountengine.gocryptfs.engine import gocryptfs_engine
from nbkp.mountengine.restore import UmountGoal
from nbkp.mountengine.results import (
    MountFailureKind,
    UmountFailureKind,
)
from nbkp.remote.dispatch import run_on_volume
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.throwaway import run_as_root
from tests._runtimes import Capability
from tests._storage_fixtures import ssh_exec, ssh_run
from tests._storage_fixtures.layouts import create_image_file
from tests.integration_remote.encrypted_folders import (
    EncryptedFolder,
    answer_passphrase,
)

pytestmark = pytest.mark.needs(Capability.THROWAWAY_DISKS)


@pytest.fixture
def folder(storage_endpoint: SshEndpoint) -> Generator[EncryptedFolder]:
    """Return a folder that is still to be created, and is removed after the test."""
    # What a user can name a folder, and a shell or the list of mounts can trip over.
    encrypted = f"/srv/it's new, {uuid.uuid4().hex}"
    # Its parent is not there either, and only root can create it. Ubuntu lets
    # fusermount3 mount in few other places than /mnt.
    shown = f"/mnt/shown {uuid.uuid4().hex}"
    mount = GocryptfsMountConfig(encrypted_dir=encrypted, passphrase_id="docs")
    found = EncryptedFolder(storage_endpoint, mount, f"{shown}/docs")
    yield found
    umount_volumes(found.config, resolve_all_endpoints(found.config))
    paths = shlex.join([encrypted, f"{encrypted}{NEW_FOLDER_SUFFIX}", shown])
    # Not what another filesystem holds, if something is left open.
    run_as_root(storage_endpoint, f"rm -rf --one-file-system -- {paths}")


@pytest.fixture
def created(folder: EncryptedFolder) -> EncryptedFolder:
    """Return a folder that the script created."""
    code, said = folder.run(folder.script())
    assert code == 0, said
    return folder


def test_a_folder_is_created_used_and_closed(folder: EncryptedFolder) -> None:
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
    held = shlex.quote(folder.encrypted_dir)
    names = ssh_exec(folder.endpoint, f"ls -A {held}").stdout.split()
    assert len(names) == 4
    assert not {"file", "linked"} & set(names)
    assert ssh_exec(folder.endpoint, f"grep -r kept {held}", check=False).stdout == ""
    # Again: it asks nothing, and changes nothing.
    done = run_as_root(folder.endpoint, script)
    assert done.returncode == 0, done.stderr
    assert "already there" in done.stdout
    assert folder.back_up().success


def test_only_the_backup_user_can_read_it(created: EncryptedFolder) -> None:
    result = ssh_run(
        created.endpoint,
        ["stat", "--format=%U %a", created.encrypted_dir, created.path],
    )
    assert result.stdout == "testuser 700\ntestuser 700\n"


def test_a_script_that_was_stopped_starts_the_folder_over(
    folder: EncryptedFolder,
) -> None:
    """Stopped just before the folder gets its name, by a power cut."""
    script = folder.script()
    before, last, after = script.partition("    mv -T ")

    code, said = folder.run(f"{before}    new_folder=\n    stop stopped\n{last}{after}")

    assert (code, "stopped" in said) == (1, True), said
    assert folder.kind() is CreationKind.UNFINISHED
    code, said = folder.run(script)
    assert code == 0, said
    assert folder.back_up().success


def test_a_script_that_fails_leaves_nothing(folder: EncryptedFolder) -> None:
    before, last, after = folder.script().partition("    mv -T ")

    code, said = folder.run(f"{before}    stop stopped\n{last}{after}")

    assert code == 1, said
    assert folder.kind() is CreationKind.READY


def test_files_that_are_there_are_left_alone(folder: EncryptedFolder) -> None:
    script = folder.script()
    encrypted = shlex.quote(folder.encrypted_dir)
    run_as_root(folder.endpoint, f"mkdir {encrypted} && touch {encrypted}/mine")

    assert folder.kind() is CreationKind.NOT_EMPTY
    code, said = folder.run(script)

    assert code == 1
    assert "holds files already" in said
    held = ssh_run(folder.endpoint, ["ls", "-A", folder.encrypted_dir])
    assert held.stdout == "mine\n"


def test_a_wrong_passphrase_opens_nothing(created: EncryptedFolder) -> None:
    [result] = mount_volumes(
        created.config,
        resolve_all_endpoints(created.config),
        lambda _: SecretStr("another"),
    )

    assert result.failure_reason is MountFailureKind.UNLOCK_FAILED
    assert created.is_open() is False


def test_one_that_was_open_stays_open(created: EncryptedFolder) -> None:
    resolved = resolve_all_endpoints(created.config)
    [first] = mount_volumes(created.config, resolved, answer_passphrase)
    assert first.success, mount_failure_detail(first)

    assert created.back_up().success

    assert created.is_open() is True
    [end] = umount_volumes(created.config, resolved)
    assert end.success, umount_failure_detail(end)
    assert created.is_open() is False


def test_one_in_use_is_reported_and_stays_open(created: EncryptedFolder) -> None:
    resolved = resolve_all_endpoints(created.config)
    mount_volumes(created.config, resolved, answer_passphrase)
    ssh_exec(
        created.endpoint,
        f"cd {shlex.quote(created.path)} && exec >/dev/null 2>&1 </dev/null;"
        " sleep 30 & echo $! >/tmp/nbkp-holds-folder",
    )

    # Without the seconds between the attempts.
    assert isinstance(created.mount, GocryptfsMountConfig)
    result = replace(gocryptfs_engine(created.mount), sleep=lambda _: None).umount(
        created.volume,
        resolved,
        goal=UmountGoal(unmount=True, lock=True, detach=False),
        run=run_on_volume,
    )

    assert result.failure_reason is UmountFailureKind.UNMOUNT_FAILED
    assert created.is_open() is True
    ssh_exec(created.endpoint, 'kill "$(cat /tmp/nbkp-holds-folder)"')


def test_a_folder_that_is_not_there(folder: EncryptedFolder) -> None:
    [result] = mount_volumes(
        folder.config,
        resolve_all_endpoints(folder.config),
        answer_passphrase,
    )
    assert result.failure_reason is MountFailureKind.DEVICE_NOT_PRESENT


def test_a_folder_on_a_disk_image_is_opened_after_it(
    folder: EncryptedFolder,
    image_prefix: str,
) -> None:
    image = f"{image_prefix}{uuid.uuid4().hex}.img"
    drive = {"filesystem": "ext4", "size": "40MiB"}
    outer = create_image_file(
        folder.endpoint,
        image,
        {"outer": {"device_uuid": str(uuid.uuid4()), "drive": drive}},
    )
    try:
        with managed_mount(
            outer,
            resolve_all_endpoints(outer),
            answer_passphrase,
        ) as found:
            path = found[0].volumes[VolumeSlug("outer")].path
        inside = replace(
            folder,
            mount=GocryptfsMountConfig(
                encrypted_dir=f"{path}/encrypted",
                on_volume="outer",
                passphrase_id="docs",
            ),
            others=tuple(
                v for v in outer.volumes.values() if isinstance(v, RemoteVolume)
            ),
        )
        # Its image has to be mounted first.
        assert inside.kind() is CreationKind.NOT_ATTACHED
        with managed_mount(outer, resolve_all_endpoints(outer), answer_passphrase):
            code, said = inside.run(inside.script())
            assert code == 0, said

        assert inside.back_up().success

        # Closed in the other order, or the image would still be in use.
        attached = ssh_exec(
            folder.endpoint,
            f"/usr/sbin/losetup --noheadings --associated {shlex.quote(image)}",
        )
        assert attached.stdout == ""
    finally:
        ssh_run(folder.endpoint, ["rm", "-f", image])
