"""Tests for finding mount-managed volumes' mountpoints when a script is generated."""

from nbkp.config import (
    Config,
    LocalVolume,
    RemoteVolume,
    SshEndpoint,
    SyncSlug,
    UdisksMountConfig,
    VolumeSlug,
)
from nbkp.sh import MountpointErrorKind, UnresolvedMountpoint, discover_mountpoints
from tests.fakes import FakeCommandRunner, completed
from tests.sh.test_sh import mount_managed_config

_MOUNTPOINT = "/run/media/backup/usb"


def _mounted_at(path: str) -> FakeCommandRunner:
    return FakeCommandRunner().on(
        "findmnt",
        returns=completed(stdout=f"/dev/sdb1 {path}\n"),
    )


class TestDiscoverMountpoints:
    def test_a_mounted_volume_gets_its_current_mountpoint(self) -> None:
        result = discover_mountpoints(
            mount_managed_config(),
            {},
            run=_mounted_at(_MOUNTPOINT),
        )

        assert result.discovered == {"dst": _MOUNTPOINT}
        assert result.config.volumes[VolumeSlug("dst")].path == _MOUNTPOINT
        assert result.unresolved == {}

    def test_a_volume_that_is_not_mounted_keeps_no_path(self) -> None:
        # findmnt exits 1, silently, when nothing is mounted from the device.
        run = FakeCommandRunner().on("findmnt", returns=completed(returncode=1))

        result = discover_mountpoints(mount_managed_config(), {}, run=run)

        assert result.config.volumes[VolumeSlug("dst")].path is None
        assert result.unresolved == {
            "dst": UnresolvedMountpoint(MountpointErrorKind.NOT_MOUNTED),
        }

    def test_a_failed_probe_is_unresolved_not_unmounted(self) -> None:
        run = FakeCommandRunner().on(
            "findmnt",
            returns=completed(returncode=1, stderr="findmnt: permission denied"),
        )

        result = discover_mountpoints(mount_managed_config(), {}, run=run)

        assert result.unresolved == {
            "dst": UnresolvedMountpoint(
                MountpointErrorKind.PROBE_FAILED,
                command="findmnt",
                exit_code=1,
                stderr="findmnt: permission denied",
            ),
        }

    def test_a_missing_local_tool_is_named(self) -> None:
        run = FakeCommandRunner().on(
            "findmnt",
            returns=FileNotFoundError(2, "No such file", "findmnt"),
        )

        result = discover_mountpoints(mount_managed_config(), {}, run=run)

        assert result.unresolved == {
            "dst": UnresolvedMountpoint(
                MountpointErrorKind.TOOL_NOT_INSTALLED,
                command="findmnt",
            ),
        }

    def test_an_unreachable_host_is_unresolved(self) -> None:
        run = FakeCommandRunner().on("findmnt", returns=TimeoutError("timed out"))

        result = discover_mountpoints(mount_managed_config(), {}, run=run)

        assert result.unresolved == {
            "dst": UnresolvedMountpoint(
                MountpointErrorKind.UNREACHABLE,
                error="timed out",
            ),
        }

    def test_a_volume_with_a_path_is_not_probed(self) -> None:
        run = _mounted_at(_MOUNTPOINT)
        config = mount_managed_config()
        dst = config.volumes[VolumeSlug("dst")].model_copy(update={"path": "/mnt/usb"})
        config = config.model_copy(update={"volumes": {**config.volumes, "dst": dst}})

        result = discover_mountpoints(config, {}, run=run)

        assert result.config is config
        assert run.calls == []

    def test_only_the_volumes_of_enabled_syncs_are_probed(self) -> None:
        run = _mounted_at(_MOUNTPOINT)
        config = mount_managed_config()
        sync = config.syncs[SyncSlug("my-sync")].model_copy(update={"enabled": False})
        spare = LocalVolume(
            slug="spare",
            mount=UdisksMountConfig(device_uuid="0c1d2e3f-4a5b-4c6d-8e7f-001122334455"),
        )
        config = config.model_copy(
            update={
                "syncs": {"my-sync": sync},
                "volumes": {**config.volumes, "spare": spare},
            },
        )

        result = discover_mountpoints(config, {}, run=run)

        assert result.discovered == {}
        assert run.calls == []

    def test_a_location_excluded_volume_is_not_probed(self) -> None:
        run = _mounted_at(_MOUNTPOINT)
        config = _remote_mount_managed_config()

        result = discover_mountpoints(config, {}, run=run)

        assert result.discovered == {}
        assert result.unresolved == {}
        assert run.calls == []


def _remote_mount_managed_config() -> Config:
    """Put the destination on a remote mount-managed volume with no path."""
    config = mount_managed_config()
    dst = RemoteVolume(
        slug="dst",
        ssh_endpoint="nas",
        mount=UdisksMountConfig(device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6"),
    )
    return config.model_copy(
        update={
            "ssh_endpoints": {"nas": SshEndpoint(slug="nas", host="nas.example.com")},
            "volumes": {**config.volumes, "dst": dst},
        },
    )
