"""Tests for preflight comparing the drives with the config."""

import json
from collections.abc import Mapping

import pytest

from nbkp.config import (
    DriveConfig,
    LocalVolume,
    LuksEncryptionConfig,
    SshEndpointSlug,
    UdisksMountConfig,
    VolumeSlug,
)
from nbkp.disks import MountToolCapabilities
from nbkp.preflight.status.ssh import (
    HostToolCapabilities,
    SshEndpointDiagnostics,
    SshEndpointStatus,
)
from nbkp.preflight.status.volume import (
    INACTIVE_VOLUME_ERRORS,
    VolumeErrorKind,
    VolumeStatus,
)
from nbkp.preflight.volume_checks import observe_volume
from tests.fakes import FakeCommandRunner, completed

_UUID = "44444444-4444-4444-8444-444444444444"
_OTHER = "55555555-5555-4555-8555-555555555555"
_DISK = "/dev/disk/by-id/usb-A"

_TOOLS = HostToolCapabilities(
    has_rsync=True,
    rsync_version_ok=True,
    has_btrfs=True,
    has_stat=True,
    has_findmnt=True,
    has_zfs=False,
)


def _host(uuid: str = _UUID, label: str = "photos") -> FakeCommandRunner:
    """Return a host with one drive, which is not mounted."""
    disk: Mapping[str, object] = {
        "name": "sda",
        "path": "/dev/sda",
        "type": "disk",
        "size": None,
        "fstype": "ext4",
        "uuid": uuid,
        "label": label,
        "partlabel": None,
        "partuuid": None,
    }
    return (
        FakeCommandRunner()
        .on(
            "lsblk",
            "--json",
            returns=completed(stdout=json.dumps({"blockdevices": [disk]})),
        )
        .on("readlink", returns=completed(stdout="/dev/sda\n"))
        # Neither the sentinel nor the by-uuid link of the drive.
        .on("test", returns=completed(1))
    )


def _errors(
    run: FakeCommandRunner,
    mount: UdisksMountConfig | None = None,
    tools: MountToolCapabilities | None = None,
) -> list[VolumeErrorKind]:
    volume = LocalVolume(
        slug="drive",
        path="/mnt/drive",
        mount=mount
        or UdisksMountConfig(
            device_uuid=_UUID,
            drive=DriveConfig(disk=_DISK, filesystem_label="photos"),
        ),
    )
    diagnostics = observe_volume(
        volume,
        _TOOLS,
        resolved_endpoints={},
        mount_tools=tools,
        platform="linux",
        run=run,
    )
    ssh = SshEndpointStatus.from_diagnostics(
        SshEndpointSlug("localhost"),
        SshEndpointDiagnostics(host_tools=_TOOLS),
    )
    return VolumeStatus.from_diagnostics(
        VolumeSlug("drive"),
        volume,
        ssh,
        diagnostics,
    ).errors


def test_a_drive_that_matches_adds_nothing() -> None:
    errors = _errors(_host())

    assert VolumeErrorKind.DRIVE_MISMATCH not in errors
    assert VolumeErrorKind.DRIVE_UNREADABLE not in errors


def test_a_wrong_label_is_an_error_of_its_own() -> None:
    [first, *_] = _errors(_host(label="videos"))

    assert first is VolumeErrorKind.DRIVE_MISMATCH


def test_a_disk_that_holds_another_drive_is_not_a_drive_that_is_away() -> None:
    errors = _errors(_host(uuid=_OTHER))

    assert errors == [VolumeErrorKind.DRIVE_MISMATCH]
    # Not a sync to skip without a word.
    assert not INACTIVE_VOLUME_ERRORS & set(errors)


def test_a_drive_that_is_away_is_only_that() -> None:
    mount = UdisksMountConfig(device_uuid=_OTHER)

    assert _errors(_host(), mount) == [VolumeErrorKind.DEVICE_NOT_PRESENT]


@pytest.mark.parametrize("answer", [completed(1, stderr="no sysfs"), completed()])
def test_a_check_that_fails_is_not_a_check_that_passes(answer: object) -> None:
    run = _host()
    run.rules[0].responses[:] = [answer]  # ty: ignore[invalid-assignment] -- a response

    assert _errors(run)[0] is VolumeErrorKind.DRIVE_UNREADABLE


def test_a_host_without_lsblk_says_so_once() -> None:
    run = _host()

    errors = _errors(run, tools=MountToolCapabilities(has_lsblk=False))

    assert VolumeErrorKind.DRIVE_UNREADABLE not in errors
    assert not any(command[:2] == ["lsblk", "--json"] for command in run.commands)


def test_a_drive_that_is_not_set_up_is_skipped() -> None:
    mount = UdisksMountConfig(
        encryption=LuksEncryptionConfig(passphrase_id="p"),
        drive=DriveConfig(disk=_DISK),
    )

    assert _errors(_host(), mount) == [VolumeErrorKind.DRIVE_NOT_SET_UP]
