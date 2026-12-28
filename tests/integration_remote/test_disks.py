"""
Integration tests: mount management detection and LUKS operations.

They mount the storage host's volumes, a LUKS-encrypted one included, through udisks.
"""

import pytest
from pydantic import SecretStr

from nbkp.config import (
    Config,
    LuksEncryptionConfig,
    RemoteVolume,
    SshEndpoint,
    UdisksMountConfig,
)
from nbkp.disks.mounting import mount_volumes, umount_volumes
from nbkp.disks.output import mount_failure_detail
from nbkp.disks.session import managed_mount
from nbkp.mountengine.observation import build_mount_observations
from nbkp.mountengine.results import MountFailureKind
from nbkp.mountengine.udisks.commands import (
    build_lock_command,
    build_unlock_command,
    build_unmount_command,
)
from nbkp.mountengine.udisks.detection import (
    detect_device_present,
    discover_cleartext_device,
    find_mountpoint,
    resolve_target_device,
)
from nbkp.mountengine.udisks.device import UuidDevice
from nbkp.mountengine.udisks.lifecycle import mount_volume, run_udisks, umount_volume
from nbkp.remote.dispatch import run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints
from tests._storage_fixtures import (
    LUKS_PASSPHRASE,
    resolved_endpoints_for,
    ssh_exec,
    udisks_diagnostics,
)
from tests.fakes import BodyError


def _unlock_luks(
    volume: RemoteVolume,
    resolved: ResolvedEndpoints,
    luks_uuid: str,
) -> None:
    """Unlock the LUKS container via the production udisksctl builder."""
    run_udisks(
        build_unlock_command(UuidDevice(luks_uuid)),
        volume,
        resolved,
        stdin=LUKS_PASSPHRASE,
    )


def _lock_luks(
    volume: RemoteVolume,
    resolved: ResolvedEndpoints,
    luks_uuid: str,
) -> None:
    """Lock the LUKS container via the production udisksctl builder."""
    run_udisks(build_lock_command(UuidDevice(luks_uuid)), volume, resolved)


def _cleanup(
    volume: RemoteVolume,
    resolved: ResolvedEndpoints,
    luks_uuid: str,
) -> None:
    """Idempotent cleanup: umount + lock via udisksctl (ignore errors)."""
    assert volume.mount is not None
    device = resolve_target_device(volume, volume.mount, resolved)
    if device is not None:
        run_on_volume(build_unmount_command(device.path), volume, resolved)
    _lock_luks(volume, resolved, luks_uuid)


class TestDetectDevicePresent:
    def test_present(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
        luks_uuid: str,
    ) -> None:
        """UUID symlink exists in /dev/disk/by-uuid/."""
        resolved = resolved_endpoints_for(storage_endpoint, remote_encrypted_volume)
        assert detect_device_present(
            remote_encrypted_volume,
            UuidDevice(luks_uuid),
            resolved,
        )

    def test_not_present(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
    ) -> None:
        """Fake UUID is not found."""
        resolved = resolved_endpoints_for(storage_endpoint, remote_encrypted_volume)
        assert not detect_device_present(
            remote_encrypted_volume,
            UuidDevice("00000000-0000-0000-0000-000000000000"),
            resolved,
        )


class TestDiscoverCleartextDevice:
    def test_none_when_locked(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
        luks_uuid: str,
    ) -> None:
        """No cleartext device while the LUKS container is locked."""
        resolved = resolved_endpoints_for(storage_endpoint, remote_encrypted_volume)
        assert (
            discover_cleartext_device(
                remote_encrypted_volume,
                UuidDevice(luks_uuid),
                resolved,
            )
            is None
        )

    def test_mapper_after_unlock(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
        luks_uuid: str,
    ) -> None:
        """A ``/dev/mapper`` device appears after unlock."""
        resolved = resolved_endpoints_for(storage_endpoint, remote_encrypted_volume)
        _unlock_luks(remote_encrypted_volume, resolved, luks_uuid)
        try:
            device = discover_cleartext_device(
                remote_encrypted_volume,
                UuidDevice(luks_uuid),
                resolved,
            )
            assert device is not None
            assert device.path.startswith("/dev/mapper/")
        finally:
            _lock_luks(remote_encrypted_volume, resolved, luks_uuid)

    def test_none_after_lock(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
        luks_uuid: str,
    ) -> None:
        resolved = resolved_endpoints_for(storage_endpoint, remote_encrypted_volume)
        _unlock_luks(remote_encrypted_volume, resolved, luks_uuid)
        _lock_luks(remote_encrypted_volume, resolved, luks_uuid)
        assert (
            discover_cleartext_device(
                remote_encrypted_volume,
                UuidDevice(luks_uuid),
                resolved,
            )
            is None
        )


class TestLuksLifecycle:
    def test_unlock_mount_umount_lock(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
        luks_uuid: str,
    ) -> None:
        """Full LUKS lifecycle via production mount_volume/umount_volume."""
        resolved = resolved_endpoints_for(storage_endpoint, remote_encrypted_volume)
        mount_config = remote_encrypted_volume.mount
        assert mount_config is not None

        result = mount_volume(
            remote_encrypted_volume,
            mount_config,
            resolved,
            lambda _: SecretStr(LUKS_PASSPHRASE),
        )
        assert result.success, udisks_diagnostics(
            storage_endpoint,
            remote_encrypted_volume,
            result.failure,
        )
        assert result.unlocked is True
        assert result.mounted is True

        try:
            ssh_exec(
                storage_endpoint,
                f"echo 'luks-test-data' > {remote_encrypted_volume.path}/test-file.txt",
            )
            read_result = ssh_exec(
                storage_endpoint,
                f"cat {remote_encrypted_volume.path}/test-file.txt",
            )
            assert read_result.stdout.strip() == "luks-test-data"

            umount_result = umount_volume(
                remote_encrypted_volume,
                mount_config,
                resolved,
            )
            assert umount_result.success, umount_result.failure

            ls_result = ssh_exec(
                storage_endpoint,
                f"ls {remote_encrypted_volume.path}/test-file.txt 2>/dev/null",
                check=False,
            )
            assert ls_result.returncode != 0
        finally:
            _cleanup(remote_encrypted_volume, resolved, luks_uuid)

    def test_data_persists_across_remount(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
        luks_uuid: str,
    ) -> None:
        """Data written to encrypted volume survives umount/remount."""
        resolved = resolved_endpoints_for(storage_endpoint, remote_encrypted_volume)
        mount_config = remote_encrypted_volume.mount
        assert mount_config is not None

        try:
            result = mount_volume(
                remote_encrypted_volume,
                mount_config,
                resolved,
                lambda _: SecretStr(LUKS_PASSPHRASE),
            )
            assert result.success, udisks_diagnostics(
                storage_endpoint,
                remote_encrypted_volume,
                result.failure,
            )

            ssh_exec(
                storage_endpoint,
                f"echo 'persist-test' > {remote_encrypted_volume.path}/persist.txt",
            )
            umount_volume(remote_encrypted_volume, mount_config, resolved)

            result = mount_volume(
                remote_encrypted_volume,
                mount_config,
                resolved,
                lambda _: SecretStr(LUKS_PASSPHRASE),
            )
            assert result.success, udisks_diagnostics(
                storage_endpoint,
                remote_encrypted_volume,
                result.failure,
            )

            read_result = ssh_exec(
                storage_endpoint,
                f"cat {remote_encrypted_volume.path}/persist.txt",
            )
            assert read_result.stdout.strip() == "persist-test"
        finally:
            _cleanup(remote_encrypted_volume, resolved, luks_uuid)


def _make_config(
    server: SshEndpoint,
    volume: RemoteVolume,
) -> tuple[Config, ResolvedEndpoints]:
    """Build a minimal Config + ResolvedEndpoints for a single volume."""
    config = Config(
        ssh_endpoints={"test-server": server},
        volumes={volume.slug: volume},
    )
    resolved = resolved_endpoints_for(server, volume)
    return config, resolved


class TestFindMountpoint:
    @pytest.mark.usefixtures("luks_uuid")
    def test_none_when_umounted(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
    ) -> None:
        resolved = resolved_endpoints_for(storage_endpoint, remote_encrypted_volume)
        mount_config = remote_encrypted_volume.mount
        assert mount_config is not None
        # While locked there is no cleartext device, so target resolves to None.
        device = resolve_target_device(remote_encrypted_volume, mount_config, resolved)
        assert (
            device is None
            or find_mountpoint(remote_encrypted_volume, device, resolved) is None
        )

    def test_target_after_mount(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
        luks_uuid: str,
    ) -> None:
        resolved = resolved_endpoints_for(storage_endpoint, remote_encrypted_volume)
        mount_config = remote_encrypted_volume.mount
        assert mount_config is not None

        result = mount_volume(
            remote_encrypted_volume,
            mount_config,
            resolved,
            lambda _: SecretStr(LUKS_PASSPHRASE),
        )
        assert result.success, udisks_diagnostics(
            storage_endpoint,
            remote_encrypted_volume,
            result.failure,
        )
        try:
            device = resolve_target_device(
                remote_encrypted_volume,
                mount_config,
                resolved,
            )
            assert device is not None
            assert (
                find_mountpoint(remote_encrypted_volume, device, resolved) is not None
            )
        finally:
            _cleanup(remote_encrypted_volume, resolved, luks_uuid)


class TestMountVolumeIdempotency:
    def test_mount_already_mounted_succeeds(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
        luks_uuid: str,
    ) -> None:
        """Mounting an already-mounted volume succeeds (skip logic)."""
        resolved = resolved_endpoints_for(storage_endpoint, remote_encrypted_volume)
        mount_config = remote_encrypted_volume.mount
        assert mount_config is not None

        result1 = mount_volume(
            remote_encrypted_volume,
            mount_config,
            resolved,
            lambda _: SecretStr(LUKS_PASSPHRASE),
        )
        assert result1.success, udisks_diagnostics(
            storage_endpoint,
            remote_encrypted_volume,
            mount_failure_detail(result1),
        )
        try:
            result2 = mount_volume(
                remote_encrypted_volume,
                mount_config,
                resolved,
                lambda _: SecretStr(LUKS_PASSPHRASE),
            )
            assert result2.success, udisks_diagnostics(
                storage_endpoint,
                remote_encrypted_volume,
                mount_failure_detail(result2),
            )
        finally:
            _cleanup(remote_encrypted_volume, resolved, luks_uuid)

    @pytest.mark.usefixtures("luks_uuid")
    def test_mount_device_not_present_returns_structured_failure(
        self,
        storage_endpoint: SshEndpoint,
    ) -> None:
        """mount_volume with a fake UUID returns DEVICE_NOT_PRESENT."""
        volume = RemoteVolume(
            slug="test-missing-device",
            ssh_endpoint="test-server",
            path="/srv/btrfs-encrypted-backups",
            mount=UdisksMountConfig(
                device_uuid="00000000-0000-0000-0000-000000000000",
                encryption=LuksEncryptionConfig(passphrase_id="test-luks"),
            ),
        )
        resolved = resolved_endpoints_for(storage_endpoint, volume)
        mount_config = volume.mount
        assert mount_config is not None

        result = mount_volume(
            volume,
            mount_config,
            resolved,
            lambda _: SecretStr(LUKS_PASSPHRASE),
        )
        assert not result.success
        assert result.failure_reason == MountFailureKind.DEVICE_NOT_PRESENT


class TestUmountVolumeIdempotency:
    def test_umount_already_umounted_succeeds(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
    ) -> None:
        resolved = resolved_endpoints_for(storage_endpoint, remote_encrypted_volume)
        mount_config = remote_encrypted_volume.mount
        assert mount_config is not None

        result = umount_volume(remote_encrypted_volume, mount_config, resolved)
        assert result.success


class TestMountObservations:
    @pytest.mark.usefixtures("luks_uuid")
    def test_observations_after_successful_mount(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
    ) -> None:
        """Observations from a successful mount reflect actual state."""
        config, resolved = _make_config(storage_endpoint, remote_encrypted_volume)
        mount_results = mount_volumes(
            config,
            resolved,
            lambda _: SecretStr(LUKS_PASSPHRASE),
        )
        try:
            assert len(mount_results) == 1
            assert mount_results[0].success, udisks_diagnostics(
                storage_endpoint,
                remote_encrypted_volume,
                mount_failure_detail(mount_results[0]),
            )

            observations = build_mount_observations(mount_results)
            slug = remote_encrypted_volume.slug
            assert slug in observations
            obs = observations[slug]
            assert obs.device_present is True
            assert obs.unlocked is True
            assert obs.mounted is True
        finally:
            umount_volumes(config, resolved)

    @pytest.mark.usefixtures("luks_uuid")
    def test_observations_after_device_not_present(
        self,
        storage_endpoint: SshEndpoint,
    ) -> None:
        """Observations from a failed mount capture device_present=False."""
        volume = RemoteVolume(
            slug="test-missing",
            ssh_endpoint="test-server",
            path="/srv/btrfs-encrypted-backups",
            mount=UdisksMountConfig(
                device_uuid="00000000-0000-0000-0000-000000000000",
                encryption=LuksEncryptionConfig(passphrase_id="test-luks"),
            ),
        )
        config, resolved = _make_config(storage_endpoint, volume)
        mount_results = mount_volumes(
            config,
            resolved,
            lambda _: SecretStr(LUKS_PASSPHRASE),
        )
        assert len(mount_results) == 1
        assert not mount_results[0].success

        observations = build_mount_observations(mount_results)
        slug = volume.slug
        assert slug in observations
        obs = observations[slug]
        assert obs.device_present is False


class TestManagedMount:
    @pytest.mark.usefixtures("luks_uuid")
    def test_mounts_and_umounts(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
    ) -> None:
        config, resolved = _make_config(storage_endpoint, remote_encrypted_volume)
        with managed_mount(config, resolved, lambda _: SecretStr(LUKS_PASSPHRASE)) as (
            _resolved_config,
            _obs,
        ):
            ssh_exec(
                storage_endpoint,
                f"echo 'managed-test' > {remote_encrypted_volume.path}/managed.txt",
            )
            read = ssh_exec(
                storage_endpoint,
                f"cat {remote_encrypted_volume.path}/managed.txt",
            )
            assert read.stdout.strip() == "managed-test"

        ls = ssh_exec(
            storage_endpoint,
            f"ls {remote_encrypted_volume.path}/managed.txt 2>/dev/null",
            check=False,
        )
        assert ls.returncode != 0

    @pytest.mark.usefixtures("luks_uuid")
    def test_yields_observations(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
    ) -> None:
        """managed_mount yields observations with correct state."""
        config, resolved = _make_config(storage_endpoint, remote_encrypted_volume)
        with managed_mount(config, resolved, lambda _: SecretStr(LUKS_PASSPHRASE)) as (
            _resolved_config,
            observations,
        ):
            slug = remote_encrypted_volume.slug
            assert slug in observations
            obs = observations[slug]
            assert obs.device_present is True
            assert obs.unlocked is True
            assert obs.mounted is True

    @pytest.mark.usefixtures("luks_uuid")
    def test_callbacks_invoked(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
    ) -> None:
        """Mount/umount callbacks are called with correct arguments."""
        config, resolved = _make_config(storage_endpoint, remote_encrypted_volume)
        mount_starts: list[str] = []
        mount_ends: list[tuple[str, str | None]] = []
        umount_starts: list[str] = []
        umount_ends: list[tuple[str, bool]] = []

        with managed_mount(
            config,
            resolved,
            lambda _: SecretStr(LUKS_PASSPHRASE),
            on_mount_start=mount_starts.append,
            on_mount_end=lambda slug, r: mount_ends.append(
                (slug, None if r.success else mount_failure_detail(r)),
            ),
            on_umount_start=umount_starts.append,
            on_umount_end=lambda slug, r: umount_ends.append((slug, r.success)),
        ):
            pass

        slug = remote_encrypted_volume.slug
        assert mount_starts == [slug]
        assert mount_ends == [(slug, None)]
        assert umount_starts == [slug]
        assert umount_ends == [(slug, True)]

    @pytest.mark.usefixtures("luks_uuid")
    def test_umounts_on_exception(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
    ) -> None:
        config, resolved = _make_config(storage_endpoint, remote_encrypted_volume)
        with (
            pytest.raises(BodyError),
            managed_mount(config, resolved, lambda _: SecretStr(LUKS_PASSPHRASE)),
        ):
            raise BodyError

        mount_config = remote_encrypted_volume.mount
        assert mount_config is not None
        device = resolve_target_device(remote_encrypted_volume, mount_config, resolved)
        assert (
            device is None
            or find_mountpoint(remote_encrypted_volume, device, resolved) is None
        )

    @pytest.mark.usefixtures("luks_uuid")
    def test_a_volume_found_mounted_is_left_mounted(
        self,
        storage_endpoint: SshEndpoint,
        remote_encrypted_volume: RemoteVolume,
    ) -> None:
        config, resolved = _make_config(storage_endpoint, remote_encrypted_volume)
        mount_config = remote_encrypted_volume.mount
        assert mount_config is not None

        def mountpoint() -> str | None:
            device = resolve_target_device(
                remote_encrypted_volume,
                mount_config,
                resolved,
            )
            return (
                None
                if device is None
                else find_mountpoint(remote_encrypted_volume, device, resolved)
            )

        mount_volumes(config, resolved, lambda _: SecretStr(LUKS_PASSPHRASE))
        try:
            with managed_mount(config, resolved, lambda _: SecretStr(LUKS_PASSPHRASE)):
                pass
            assert mountpoint() == remote_encrypted_volume.path
        finally:
            umount_volumes(config, resolved)
        assert mountpoint() is None


class TestUnencryptedMount:
    def test_mount_umount_unencrypted(
        self,
        storage_endpoint: SshEndpoint,
        remote_unencrypted_volume: RemoteVolume,
    ) -> None:
        """
        Full mount/umount lifecycle for a genuinely unencrypted device.

        ``device_uuid`` is the filesystem UUID; nbkp mounts it directly via
        ``udisksctl mount`` with no unlock step (the UdisksMountConfig has no
        encryption block).
        """
        volume = remote_unencrypted_volume
        resolved = resolved_endpoints_for(storage_endpoint, volume)
        mount_config = volume.mount
        assert mount_config is not None
        assert mount_config.encryption is None

        try:
            result = mount_volume(
                volume,
                mount_config,
                resolved,
                lambda _: SecretStr(""),
            )
            assert result.success, result.failure

            ssh_exec(
                storage_endpoint,
                f"echo 'unencrypted-test' > {volume.path}/unencrypted.txt",
            )
            read = ssh_exec(
                storage_endpoint,
                f"cat {volume.path}/unencrypted.txt",
            )
            assert read.stdout.strip() == "unencrypted-test"

            umount_result = umount_volume(volume, mount_config, resolved)
            assert umount_result.success, umount_result.failure
        finally:
            device = resolve_target_device(volume, mount_config, resolved)
            if device is not None:
                run_on_volume(build_unmount_command(device.path), volume, resolved)


class TestMultiDeviceBtrfs:
    def test_mount_is_found_and_unmounted_whichever_device_the_link_names(
        self,
        storage_endpoint: SshEndpoint,
        remote_multi_device_volume: RemoteVolume,
    ) -> None:
        volume = remote_multi_device_volume
        resolved = resolved_endpoints_for(storage_endpoint, volume)
        mount_config = volume.mount
        assert mount_config is not None

        def kernel_mounts() -> list[str]:
            """Return the filesystem's mountpoints, wherever udisks put them."""
            result = ssh_exec(
                storage_endpoint,
                f"findmnt -t btrfs -n -l -o UUID,TARGET | grep {uuid} || true",
            )
            return [line.split()[1] for line in result.stdout.splitlines()]

        uuid = mount_config.device_uuid
        try:
            mounted = mount_volume(
                volume,
                mount_config,
                resolved,
                lambda _: SecretStr(""),
            )
            assert mounted.success, mounted.failure
            assert mounted.effective_path == volume.path

            again = mount_volume(
                volume,
                mount_config,
                resolved,
                lambda _: SecretStr(""),
            )
            assert again.success, again.failure
            assert kernel_mounts() == [volume.path]

            umounted = umount_volume(volume, mount_config, resolved)
            assert umounted.success, umounted.failure
            assert kernel_mounts() == []
        finally:
            umount_volume(volume, mount_config, resolved)
