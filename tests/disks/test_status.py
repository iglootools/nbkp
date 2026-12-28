"""Tests for nbkp.disks.status: whether each volume was probed, and why not."""

from nbkp.config import Config, LocalVolume, UdisksMountConfig, VolumeSlug
from nbkp.disks.status import (
    VolumeStatus,
    VolumeStatusKind,
    check_mount_status,
    mount_result_statuses,
    probe_volume_status,
    unprobed_volume_statuses,
)
from nbkp.mountengine.results import LifecycleFailure, MountFailureKind, MountResult
from tests.fakes import FakeCommandRunner, completed

_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
_DRIVE_MOUNT = UdisksMountConfig(device_uuid=_UUID)
_DRIVE = LocalVolume(slug="drive", path="/mnt/drive", mount=_DRIVE_MOUNT)


class TestProbeVolumeStatus:
    def test_unreachable_host_is_a_status(self) -> None:
        run = FakeCommandRunner().on("test", returns=OSError("timed out"))

        assert probe_volume_status(_DRIVE, _DRIVE_MOUNT, {}, run=run) == VolumeStatus(
            VolumeSlug("drive"),
            VolumeStatusKind.UNREACHABLE,
            error_message="timed out",
        )

    def test_missing_local_tool_is_a_status(self) -> None:
        run = FakeCommandRunner().on(
            "test",
            returns=FileNotFoundError(2, "No such file or directory", "test"),
        )

        assert probe_volume_status(_DRIVE, _DRIVE_MOUNT, {}, run=run) == VolumeStatus(
            VolumeSlug("drive"),
            VolumeStatusKind.TOOL_NOT_INSTALLED,
            missing_tool="test",
        )


class TestCheckMountStatus:
    def test_does_not_probe_tools(self) -> None:
        run = FakeCommandRunner().on("test", "-e", returns=completed(1))
        check_mount_status(_DRIVE, _DRIVE_MOUNT, {}, run=run)
        # Device and fstab probes only: no ``udisksctl status``, no udisks
        # btrfs module lookup (``sh -c``), no ``which``.
        assert [cmd[:2] for cmd in run.commands] == [
            ["test", "-e"],
            ["findmnt", "--fstab"],
        ]


class TestUnprobedVolumeStatuses:
    def test_unmanaged_volume_is_listed_unprobed(self) -> None:
        plain = LocalVolume(slug="home", path="/home/user")
        config = Config(volumes={"drive": _DRIVE, "home": plain})

        assert unprobed_volume_statuses(config, {}) == [
            VolumeStatus(VolumeSlug("home"), VolumeStatusKind.NOT_MANAGED),
        ]


class TestMountResultStatuses:
    def test_unreachable_result_keeps_its_error(self) -> None:
        result = MountResult(
            VolumeSlug("drive"),
            success=False,
            failure_reason=MountFailureKind.UNREACHABLE,
            failure=LifecycleFailure(message="No route to host"),
        )

        assert mount_result_statuses([result]) == [
            VolumeStatus(
                VolumeSlug("drive"),
                VolumeStatusKind.UNREACHABLE,
                error_message="No route to host",
            ),
        ]

    def test_observed_result_is_probed(self) -> None:
        result = MountResult(
            VolumeSlug("drive"),
            success=True,
            device_present=True,
            mounted=True,
        )

        [status] = mount_result_statuses([result])

        assert status.kind is VolumeStatusKind.PROBED
        assert status.state.mounted is True
