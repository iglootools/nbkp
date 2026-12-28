"""
Integration tests: comparing the drives of the storage host with what a config says.

Each drive is checked twice: by nbkp, and by the script of ``--script``, which uses only
the standard tools. They must agree.
"""

from nbkp.config import Config, DriveConfig, RemoteVolume, SshEndpoint
from nbkp.disks.session import managed_mount
from nbkp.mountengine.comparison import CheckOutcome, DriveField, NotCheckedReason
from nbkp.remote.resolution import resolve_all_endpoints
from tests._storage_fixtures import LUKS_PASSPHRASE
from tests._storage_fixtures.drives import check_both_ways, outcomes


def _config(endpoint: SshEndpoint, volume: RemoteVolume, drive: DriveConfig) -> Config:
    assert volume.mount is not None
    described = volume.model_copy(
        update={"mount": volume.mount.model_copy(update={"drive": drive})},
    )
    return Config(
        ssh_endpoints={endpoint.slug: endpoint},
        volumes={volume.slug: described},
    )


def test_the_inside_of_a_locked_drive_is_checked_once_unlocked(
    storage_endpoint: SshEndpoint,
    remote_encrypted_volume: RemoteVolume,
) -> None:
    drive = DriveConfig(filesystem="btrfs")
    config = _config(storage_endpoint, remote_encrypted_volume, drive)

    locked = check_both_ways(storage_endpoint, config)
    with managed_mount(
        config,
        resolve_all_endpoints(config),
        lambda _: LUKS_PASSPHRASE,
    ):
        unlocked = check_both_ways(storage_endpoint, config)

    outside = {
        DriveField.DEVICE_UUID: CheckOutcome.OK,
        DriveField.ENCRYPTION: CheckOutcome.OK,
    }
    assert outcomes(locked) == {
        **outside,
        DriveField.FILESYSTEM: CheckOutcome.NOT_CHECKED,
    }
    assert locked.fields[-1].reason is NotCheckedReason.LOCKED
    assert outcomes(unlocked) == {**outside, DriveField.FILESYSTEM: CheckOutcome.OK}


def test_each_thing_that_is_wrong_is_found(
    storage_endpoint: SshEndpoint,
    remote_unencrypted_volume: RemoteVolume,
) -> None:
    drive = DriveConfig(
        disk="/dev/null",
        partition_label="other",
        filesystem="xfs",
        filesystem_label="other",
    )

    check = check_both_ways(
        storage_endpoint,
        _config(storage_endpoint, remote_unencrypted_volume, drive),
    )

    assert outcomes(check) == {
        DriveField.DEVICE_UUID: CheckOutcome.OK,
        DriveField.DISK: CheckOutcome.MISMATCH,
        DriveField.PARTITION_LABEL: CheckOutcome.MISMATCH,
        DriveField.ENCRYPTION: CheckOutcome.OK,
        DriveField.FILESYSTEM: CheckOutcome.MISMATCH,
        DriveField.FILESYSTEM_LABEL: CheckOutcome.MISMATCH,
    }


def test_a_filesystem_on_two_devices_is_not_a_copy(
    storage_endpoint: SshEndpoint,
    remote_multi_device_volume: RemoteVolume,
) -> None:
    drive = DriveConfig(filesystem="btrfs")

    check = check_both_ways(
        storage_endpoint,
        _config(storage_endpoint, remote_multi_device_volume, drive),
    )

    assert set(outcomes(check).values()) == {CheckOutcome.OK}
