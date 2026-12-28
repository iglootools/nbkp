"""Integration tests: volume and sync checks."""

import sys
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    LocalVolume,
    LuksEncryptionConfig,
    RemoteVolume,
    RsyncSyncConfig,
    SnapshotsConfig,
    SshEndpoint,
    SyncEndpoint,
    SyncEndpointSlug,
    SyncSlug,
    UdisksMountConfig,
)
from nbkp.mountengine.udisks.lifecycle import mount_volume, umount_volume
from nbkp.preflight import DestinationEndpointErrorKind
from nbkp.preflight.endpoint_checks import (
    observe_destination_endpoint,
    observe_source_endpoint,
)
from nbkp.preflight.snapshot_checks import (
    check_btrfs_subvolume,
    probe_filesystem_type,
)
from nbkp.preflight.testkit import check_sync, check_volume
from nbkp.preflight.volume_checks import observe_ssh_endpoint, observe_volume
from nbkp.remote.resolution import resolve_all_endpoints
from nbkp.remote.testkit.constants import (
    REMOTE_BACKUP_PATH,
    REMOTE_BTRFS_ENCRYPTED_PATH,
    REMOTE_BTRFS_PATH,
)
from nbkp.sync.testkit.seed import create_seed_sentinels
from tests._storage_fixtures import (
    LUKS_PASSPHRASE,
    create_sentinels,
    resolved_endpoints_for,
    ssh_exec,
    ssh_run,
)
from tests.fixtures.preflight import destination_status


class TestLocalVolumeCheck:
    def test_local_volume_active(self, tmp_path: Path) -> None:
        vol_path = tmp_path / "vol"
        vol_path.mkdir()
        (vol_path / ".nbkp-vol").touch()

        vol = LocalVolume(slug="local", path=str(vol_path))
        status = check_volume(vol, {}, platform=sys.platform)
        assert status.active is True

    def test_local_volume_inactive(self, tmp_path: Path) -> None:
        vol_path = tmp_path / "vol"
        vol_path.mkdir()
        # No .nbkp-vol sentinel

        vol = LocalVolume(slug="local", path=str(vol_path))
        status = check_volume(vol, {}, platform=sys.platform)
        assert status.active is False


class TestRemoteVolumeCheck:
    def test_remote_volume_active(
        self,
        storage_endpoint: SshEndpoint,
        remote_backup_volume: RemoteVolume,
    ) -> None:
        create_sentinels(storage_endpoint, REMOTE_BACKUP_PATH, [".nbkp-vol"])
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"test-remote": remote_backup_volume},
        )
        resolved = resolve_all_endpoints(config)
        status = check_volume(remote_backup_volume, resolved, platform=sys.platform)
        assert status.active is True

    def test_remote_volume_inactive(
        self,
        storage_endpoint: SshEndpoint,
        remote_backup_volume: RemoteVolume,
    ) -> None:
        # No sentinel created
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"test-remote": remote_backup_volume},
        )
        resolved = resolve_all_endpoints(config)
        status = check_volume(remote_backup_volume, resolved, platform=sys.platform)
        assert status.active is False


class TestSyncCheck:
    def test_sync_status_active(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_backup_volume: RemoteVolume,
    ) -> None:
        src_path = tmp_path / "src"
        src_vol = LocalVolume(slug="src", path=str(src_path))
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"src": src_vol, "dst": remote_backup_volume},
            sync_endpoints={
                "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
                "ep-dst": SyncEndpoint(slug="ep-dst", volume="dst"),
            },
            syncs={
                "test-sync": RsyncSyncConfig(
                    slug="test-sync",
                    source="ep-src",
                    destination="ep-dst",
                ),
            },
        )
        sync = config.syncs[SyncSlug("test-sync")]

        def _run_remote(_vol: object, command: list[str]) -> None:
            ssh_run(storage_endpoint, command)

        create_seed_sentinels(config, remote_exec=_run_remote)

        resolved = resolve_all_endpoints(config)

        status = check_sync(
            sync,
            config,
            resolved_endpoints=resolved,
            platform=sys.platform,
        )
        assert status.active is True
        assert status.errors == []


class TestBtrfsFilesystemCheck:
    def test_btrfs_path_detected(
        self,
        storage_endpoint: SshEndpoint,
        remote_btrfs_volume: RemoteVolume,
    ) -> None:
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"btrfs": remote_btrfs_volume},
        )
        resolved = resolve_all_endpoints(config)
        assert (
            probe_filesystem_type(remote_btrfs_volume, resolved, platform=sys.platform)
            == "btrfs"
        )

    def test_non_btrfs_path_detected(
        self,
        storage_endpoint: SshEndpoint,
        remote_backup_volume: RemoteVolume,
    ) -> None:
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"data": remote_backup_volume},
        )
        resolved = resolve_all_endpoints(config)
        assert probe_filesystem_type(
            remote_backup_volume,
            resolved,
            platform=sys.platform,
        ) not in (
            "btrfs",
            None,
        )


class TestBtrfsSubvolumeCheck:
    def test_subvolume_detected(
        self,
        storage_endpoint: SshEndpoint,
        remote_btrfs_volume: RemoteVolume,
    ) -> None:
        ssh_exec(
            storage_endpoint,
            f"btrfs subvolume create {REMOTE_BTRFS_PATH}/test-subvol",
        )
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"btrfs": remote_btrfs_volume},
        )
        resolved = resolve_all_endpoints(config)
        assert (
            check_btrfs_subvolume(
                remote_btrfs_volume,
                "test-subvol",
                resolved,
            )
            is True
        )

        # Cleanup
        ssh_exec(
            storage_endpoint,
            f"btrfs subvolume delete {REMOTE_BTRFS_PATH}/test-subvol",
        )

    def test_regular_dir_not_subvolume(
        self,
        storage_endpoint: SshEndpoint,
        remote_btrfs_volume: RemoteVolume,
    ) -> None:
        ssh_exec(
            storage_endpoint,
            f"mkdir -p {REMOTE_BTRFS_PATH}/regular-dir",
        )
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"btrfs": remote_btrfs_volume},
        )
        resolved = resolve_all_endpoints(config)
        assert (
            check_btrfs_subvolume(
                remote_btrfs_volume,
                "regular-dir",
                resolved,
            )
            is False
        )

        # Cleanup
        ssh_exec(
            storage_endpoint,
            f"rm -rf {REMOTE_BTRFS_PATH}/regular-dir",
        )


class TestSyncCheckBtrfs:
    def test_sync_inactive_when_not_subvolume(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_btrfs_volume: RemoteVolume,
    ) -> None:
        # Create a regular directory with staging/ (not a subvolume)
        ssh_exec(
            storage_endpoint,
            f"mkdir -p {REMOTE_BTRFS_PATH}/not-a-subvol/staging",
        )
        create_sentinels(
            storage_endpoint,
            REMOTE_BTRFS_PATH,
            [".nbkp-vol"],
        )
        create_sentinels(
            storage_endpoint,
            f"{REMOTE_BTRFS_PATH}/not-a-subvol",
            [".nbkp-dst"],
        )

        src_path = tmp_path / "src"
        src_path.mkdir()
        (src_path / ".nbkp-vol").touch()
        (src_path / ".nbkp-src").touch()

        src_vol = LocalVolume(slug="src", path=str(src_path))
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={
                "src": src_vol,
                "dst": remote_btrfs_volume,
            },
            sync_endpoints={
                "ep-src": SyncEndpoint(slug="ep-src", volume="src"),
                "ep-dst": SyncEndpoint(
                    slug="ep-dst",
                    volume="dst",
                    subdir="not-a-subvol",
                    snapshots=SnapshotsConfig(engine="btrfs"),
                ),
            },
            syncs={
                "test-sync": RsyncSyncConfig(
                    slug="test-sync",
                    source="ep-src",
                    destination="ep-dst",
                ),
            },
        )
        sync = config.syncs[SyncSlug("test-sync")]

        resolved = resolve_all_endpoints(config)

        status = check_sync(
            sync,
            config,
            resolved_endpoints=resolved,
            platform=sys.platform,
        )
        assert status.active is False
        assert (
            DestinationEndpointErrorKind.STAGING_NOT_BTRFS_SUBVOLUME
            in destination_status(status).errors
        )

        # Cleanup
        ssh_exec(
            storage_endpoint,
            f"rm -rf {REMOTE_BTRFS_PATH}/not-a-subvol",
        )


class TestObserveRemoteVolume:
    def test_observe_active_volume_capabilities(
        self,
        storage_endpoint: SshEndpoint,
        remote_backup_volume: RemoteVolume,
    ) -> None:
        create_sentinels(storage_endpoint, REMOTE_BACKUP_PATH, [".nbkp-vol"])
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"test-remote": remote_backup_volume},
        )
        resolved = resolve_all_endpoints(config)

        programs = ("git", "rclone")
        ssh_diag = observe_ssh_endpoint(
            remote_backup_volume,
            resolved,
            programs=programs,
            versioned_programs=programs,
        )
        assert ssh_diag.host_tools is not None
        assert ssh_diag.host_tools.has_rsync is True
        assert ssh_diag.host_tools.rsync_version_ok is True
        assert ssh_diag.host_tools.program_versions.keys() == {*programs}
        assert ssh_diag.host_tools.has_stat is True

        diag = observe_volume(
            remote_backup_volume,
            host_tools=ssh_diag.host_tools,
            mount_tools=ssh_diag.mount_tools,
            resolved_endpoints=resolved,
            platform=sys.platform,
        )

        assert diag.capabilities is not None
        assert diag.capabilities.sentinel_exists is True
        assert diag.capabilities.is_btrfs_filesystem is False
        assert diag.capabilities.hardlink_supported is True
        assert diag.capabilities.mount is None

    def test_observe_btrfs_volume_capabilities(
        self,
        storage_endpoint: SshEndpoint,
        remote_btrfs_volume: RemoteVolume,
    ) -> None:
        create_sentinels(storage_endpoint, REMOTE_BTRFS_PATH, [".nbkp-vol"])
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"test-btrfs": remote_btrfs_volume},
        )
        resolved = resolve_all_endpoints(config)

        ssh_diag = observe_ssh_endpoint(remote_btrfs_volume, resolved)
        assert ssh_diag.host_tools is not None

        diag = observe_volume(
            remote_btrfs_volume,
            host_tools=ssh_diag.host_tools,
            mount_tools=ssh_diag.mount_tools,
            resolved_endpoints=resolved,
            platform=sys.platform,
        )

        assert diag.capabilities is not None
        assert diag.capabilities.is_btrfs_filesystem is True
        assert diag.capabilities.btrfs_user_subvol_rm is True

    def test_observe_missing_sentinel_gives_safe_defaults(
        self,
        storage_endpoint: SshEndpoint,
        remote_backup_volume: RemoteVolume,
    ) -> None:
        # No sentinel created
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"test-remote": remote_backup_volume},
        )
        resolved = resolve_all_endpoints(config)

        ssh_diag = observe_ssh_endpoint(remote_backup_volume, resolved)
        assert ssh_diag.host_tools is not None

        diag = observe_volume(
            remote_backup_volume,
            host_tools=ssh_diag.host_tools,
            mount_tools=ssh_diag.mount_tools,
            resolved_endpoints=resolved,
            platform=sys.platform,
        )

        assert diag.capabilities is not None
        assert diag.capabilities.sentinel_exists is False


class TestObserveEndpoints:
    def test_observe_source_endpoint_with_snapshots(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_backup_volume: RemoteVolume,
    ) -> None:
        hl = SnapshotsConfig(engine="hard-link")
        src_vol = LocalVolume(slug="src", path=str(tmp_path / "src"))
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"src": src_vol, "dst": remote_backup_volume},
            sync_endpoints={
                "ep-src": SyncEndpoint(
                    slug="ep-src",
                    volume="src",
                    snapshots=hl,
                ),
                "ep-dst": SyncEndpoint(
                    slug="ep-dst",
                    volume="dst",
                    snapshots=hl,
                ),
            },
            syncs={
                "test-sync": RsyncSyncConfig(
                    slug="test-sync",
                    source="ep-src",
                    destination="ep-dst",
                ),
            },
        )

        def _run_remote(_vol: object, command: list[str]) -> None:
            ssh_run(storage_endpoint, command)

        create_seed_sentinels(config, remote_exec=_run_remote)
        resolved = resolve_all_endpoints(config)

        src_endpoint = config.sync_endpoints[SyncEndpointSlug("ep-src")]
        diag = observe_source_endpoint(src_endpoint, src_vol, resolved)

        assert diag.sentinel_exists is True
        assert diag.snapshot_dirs is not None
        assert diag.snapshot_dirs.exists is True
        assert diag.latest is not None
        assert diag.latest.exists is True
        assert diag.latest.raw_target == "/dev/null"

    def test_observe_destination_endpoint_with_snapshots(
        self,
        tmp_path: Path,
        storage_endpoint: SshEndpoint,
        remote_backup_volume: RemoteVolume,
    ) -> None:
        hl = SnapshotsConfig(engine="hard-link")
        src_vol = LocalVolume(slug="src", path=str(tmp_path / "src"))
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"src": src_vol, "dst": remote_backup_volume},
            sync_endpoints={
                "ep-src": SyncEndpoint(
                    slug="ep-src",
                    volume="src",
                    snapshots=hl,
                ),
                "ep-dst": SyncEndpoint(
                    slug="ep-dst",
                    volume="dst",
                    snapshots=hl,
                ),
            },
            syncs={
                "test-sync": RsyncSyncConfig(
                    slug="test-sync",
                    source="ep-src",
                    destination="ep-dst",
                ),
            },
        )

        def _run_remote(_vol: object, command: list[str]) -> None:
            ssh_run(storage_endpoint, command)

        create_seed_sentinels(config, remote_exec=_run_remote)
        resolved = resolve_all_endpoints(config)

        dst_endpoint = config.sync_endpoints[SyncEndpointSlug("ep-dst")]
        dst_vol = config.volumes[dst_endpoint.volume]
        # Observe SSH endpoint + volume capabilities (needed by endpoint checks)
        ssh_diag = observe_ssh_endpoint(dst_vol, resolved)
        assert ssh_diag.host_tools is not None
        vol_diag = observe_volume(
            dst_vol,
            host_tools=ssh_diag.host_tools,
            mount_tools=ssh_diag.mount_tools,
            resolved_endpoints=resolved,
            platform=sys.platform,
        )
        assert vol_diag.capabilities is not None

        diag = observe_destination_endpoint(
            dst_endpoint,
            dst_vol,
            vol_diag.capabilities,
            resolved,
            host_tools=ssh_diag.host_tools,
        )

        assert diag.sentinel_exists is True
        assert diag.endpoint_writable is True
        assert diag.snapshot_dirs is not None
        assert diag.snapshot_dirs.exists is True
        assert diag.snapshot_dirs.writable is True
        assert diag.latest is not None
        assert diag.latest.exists is True


class TestMountCapabilities:
    @pytest.mark.usefixtures("luks_uuid")
    def test_udisks_mount_capabilities_encrypted(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
    ) -> None:
        """Mount capabilities are probed for an encrypted volume after mounting."""
        resolved = resolved_endpoints_for(storage_endpoint, remote_encrypted_volume)
        mount_config = remote_encrypted_volume.mount
        assert mount_config is not None

        # Mount the volume so sentinel can be created on the btrfs filesystem
        result = mount_volume(
            remote_encrypted_volume,
            mount_config,
            resolved,
            lambda _: SecretStr(LUKS_PASSPHRASE),
        )
        assert result.success, result.failure

        try:
            create_sentinels(
                storage_endpoint,
                REMOTE_BTRFS_ENCRYPTED_PATH,
                [".nbkp-vol"],
            )

            config = Config(
                ssh_endpoints={"test-server": storage_endpoint},
                volumes={"test-encrypted": remote_encrypted_volume},
            )
            resolved = resolve_all_endpoints(config)

            ssh_diag = observe_ssh_endpoint(
                remote_encrypted_volume,
                resolved,
                mount_engines={"udisks"},
            )
            assert ssh_diag.host_tools is not None
            assert ssh_diag.mount_tools is not None
            assert ssh_diag.mount_tools.has_udisksctl is True
            assert ssh_diag.mount_tools.udisksd_running is True
            assert ssh_diag.mount_tools.has_findmnt is True
            assert ssh_diag.mount_tools.has_lsblk is True

            diag = observe_volume(
                remote_encrypted_volume,
                host_tools=ssh_diag.host_tools,
                mount_tools=ssh_diag.mount_tools,
                resolved_endpoints=resolved,
                platform=sys.platform,
            )

            assert diag.capabilities is not None
            caps = diag.capabilities
            assert caps.mount is not None
            assert caps.mount.device_present is True
            assert caps.mount.unlocked is True
            assert caps.mount.mounted is True
        finally:
            umount_volume(remote_encrypted_volume, mount_config, resolved)

    @pytest.mark.usefixtures("luks_uuid")
    def test_udisks_mount_capabilities_device_not_present(
        self,
        storage_endpoint: SshEndpoint,
    ) -> None:
        """Mount capabilities report device_present=False for a fake UUID."""
        volume = RemoteVolume(
            slug="test-fake-device",
            ssh_endpoint="test-server",
            path=REMOTE_BTRFS_ENCRYPTED_PATH,
            mount=UdisksMountConfig(
                device_uuid="00000000-0000-0000-0000-000000000000",
                encryption=LuksEncryptionConfig(passphrase_id="test-luks"),
            ),
        )
        config = Config(
            ssh_endpoints={"test-server": storage_endpoint},
            volumes={"test-fake-device": volume},
        )
        resolved = resolve_all_endpoints(config)

        ssh_diag = observe_ssh_endpoint(volume, resolved, mount_engines={"udisks"})
        assert ssh_diag.host_tools is not None

        diag = observe_volume(
            volume,
            host_tools=ssh_diag.host_tools,
            mount_tools=ssh_diag.mount_tools,
            resolved_endpoints=resolved,
            platform=sys.platform,
        )

        # Volume is not mounted, so sentinel won't exist — but mount
        # capabilities are still probed via _sentinel_only_capabilities.
        assert diag.capabilities is not None
        assert diag.capabilities.mount is not None
        assert diag.capabilities.mount.device_present is False
