"""
Tests for a mount-managed volume's probed mount state.

How it becomes the volume's preflight errors and its rendered mount status.
"""

from typing import Any

import pytest
from rich.text import Text

from nbkp.config import (
    DiskImageMountConfig,
    LocalVolume,
    LuksEncryptionConfig,
    MountConfig,
    SshEndpointSlug,
    UdisksMountConfig,
    VolumeSlug,
)
from nbkp.disks import MountCapabilities
from nbkp.mountengine.results import MountFailureKind
from nbkp.preflight.output.formatting import format_mount_status
from nbkp.preflight.status.ssh import SshEndpointDiagnostics, SshEndpointStatus
from nbkp.preflight.status.volume import (
    INACTIVE_VOLUME_ERRORS,
    VolumeCapabilities,
    VolumeDiagnostics,
    VolumeErrorKind,
    VolumeStatus,
)

_ENC_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_USB_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _base_mount_caps(**overrides: object) -> MountCapabilities:
    """Build MountCapabilities with sensible defaults, then apply overrides."""
    return MountCapabilities.model_validate(
        {
            "has_fstab_entry": True,
            "fstab_target": "/mnt/encrypted",
            "device_present": True,
            "mounted": True,
            **overrides,
        },
    )


def _base_caps(
    *,
    sentinel_exists: bool = True,
    **mount_overrides: object,
) -> VolumeCapabilities:
    """Build VolumeCapabilities with mount defaults, then apply overrides."""
    return VolumeCapabilities(
        sentinel_exists=sentinel_exists,
        is_btrfs_filesystem=False,
        hardlink_supported=True,
        reflink_supported=False,
        btrfs_user_subvol_rm=False,
        mount=_base_mount_caps(**mount_overrides),
    )


def _encrypted_mount() -> UdisksMountConfig:
    return UdisksMountConfig(
        device_uuid=_ENC_UUID,
        encryption=LuksEncryptionConfig(passphrase_id="encrypted"),
    )


def _unencrypted_mount() -> UdisksMountConfig:
    return UdisksMountConfig(device_uuid=_USB_UUID)


def _encrypted_vol() -> LocalVolume:
    return LocalVolume(
        slug="encrypted",
        path="/mnt/encrypted",
        mount=_encrypted_mount(),
    )


def _active_ssh_endpoint_status() -> SshEndpointStatus:
    return SshEndpointStatus.from_diagnostics(
        slug=SshEndpointSlug("localhost"),
        diagnostics=SshEndpointDiagnostics(),
    )


def _volume_errors(
    diag: VolumeDiagnostics,
    mount: MountConfig | None,
) -> list[VolumeErrorKind]:
    """Return the errors of the encrypted-path local volume, mounted by *mount*."""
    vol = LocalVolume(slug="v", path="/mnt/encrypted", mount=mount)
    return VolumeStatus.from_diagnostics(
        VolumeSlug("v"),
        vol,
        _active_ssh_endpoint_status(),
        diag,
    ).errors


class TestVolumeErrorsMountUpgrades:
    """
    A recorded lifecycle failure upgrades a missing sentinel's error.

    When the sentinel is missing and a mount-managed volume recorded a lifecycle
    failure, the generic SENTINEL_NOT_FOUND is upgraded to the most actionable
    VolumeErrorKind.
    """

    def _diag(
        self,
        *,
        sentinel_exists: bool = False,
        **mount_overrides: object,
    ) -> VolumeDiagnostics:
        return VolumeDiagnostics(
            capabilities=_base_caps(
                sentinel_exists=sentinel_exists,
                **mount_overrides,
            ),
        )

    def test_not_authorized_upgrades_to_polkit_rules_missing(self) -> None:
        errors = _volume_errors(
            self._diag(
                device_present=True,
                unlocked=False,
                mounted=None,
                mount_failure_reason=MountFailureKind.NOT_AUTHORIZED,
            ),
            _encrypted_mount(),
        )
        assert VolumeErrorKind.POLKIT_RULES_MISSING in errors
        assert VolumeErrorKind.SENTINEL_NOT_FOUND not in errors
        assert VolumeErrorKind.VOLUME_NOT_MOUNTED not in errors

    def test_passphrase_not_available_upgrades(self) -> None:
        errors = _volume_errors(
            self._diag(
                device_present=True,
                unlocked=False,
                mounted=None,
                mount_failure_reason=MountFailureKind.PASSPHRASE_NOT_AVAILABLE,
            ),
            _encrypted_mount(),
        )
        assert errors == [VolumeErrorKind.PASSPHRASE_NOT_AVAILABLE]

    def test_unlock_failed_upgrades(self) -> None:
        errors = _volume_errors(
            self._diag(
                device_present=True,
                unlocked=False,
                mounted=None,
                mount_failure_reason=MountFailureKind.UNLOCK_FAILED,
            ),
            _encrypted_mount(),
        )
        assert VolumeErrorKind.UNLOCK_FAILED in errors
        assert VolumeErrorKind.SENTINEL_NOT_FOUND not in errors

    @pytest.mark.parametrize(
        ("reason", "error"),
        [
            (MountFailureKind.IMAGE_UNREADABLE, VolumeErrorKind.IMAGE_UNREADABLE),
            (MountFailureKind.ATTACH_FAILED, VolumeErrorKind.ATTACH_FAILED),
            (MountFailureKind.IMAGE_MISMATCH, VolumeErrorKind.IMAGE_MISMATCH),
            (
                MountFailureKind.LOGICAL_VOLUME_NOT_FOUND,
                VolumeErrorKind.LOGICAL_VOLUME_NOT_FOUND,
            ),
            (MountFailureKind.PARTITION_NOT_FOUND, VolumeErrorKind.PARTITION_NOT_FOUND),
        ],
    )
    def test_image_failures_upgrade(
        self,
        reason: MountFailureKind,
        error: VolumeErrorKind,
    ) -> None:
        diag = self._diag(attached=False, mounted=False, mount_failure_reason=reason)
        assert _volume_errors(diag, _encrypted_mount()) == [error]

    def test_an_image_nobody_can_look_for_is_not_an_inactive_volume(self) -> None:
        diag = self._diag(mount_failure_reason=MountFailureKind.IMAGE_UNREADABLE)
        [error] = _volume_errors(diag, _encrypted_mount())
        assert error not in INACTIVE_VOLUME_ERRORS

    def test_missing_passphrase_id_upgrades(self) -> None:
        diag = self._diag(
            attached=False,
            mounted=False,
            mount_failure_reason=MountFailureKind.PASSPHRASE_ID_MISSING,
        )
        errors = _volume_errors(diag, DiskImageMountConfig(image="/Users/me/docs.dmg"))
        assert errors == [VolumeErrorKind.PASSPHRASE_ID_MISSING]

    def test_mount_failed_upgrades(self) -> None:
        errors = _volume_errors(
            self._diag(
                device_present=True,
                unlocked=True,
                mounted=False,
                mount_failure_reason=MountFailureKind.MOUNT_FAILED,
            ),
            _encrypted_mount(),
        )
        assert VolumeErrorKind.MOUNT_FAILED in errors
        assert VolumeErrorKind.VOLUME_NOT_MOUNTED not in errors

    def test_device_not_present(self) -> None:
        errors = _volume_errors(
            self._diag(device_present=False, mounted=None),
            _encrypted_mount(),
        )
        assert VolumeErrorKind.DEVICE_NOT_PRESENT in errors
        assert VolumeErrorKind.SENTINEL_NOT_FOUND not in errors

    def test_image_not_found(self) -> None:
        errors = _volume_errors(
            self._diag(device_present=False, mounted=None),
            DiskImageMountConfig(image="/Users/me/docs.dmg", passphrase_id="docs"),
        )
        assert errors == [VolumeErrorKind.IMAGE_NOT_FOUND]

    @pytest.mark.parametrize(
        ("state", "error"),
        [
            ({"device_present": False}, VolumeErrorKind.IMAGE_NOT_FOUND),
            (
                {
                    "device_present": True,
                    "mount_failure_reason": MountFailureKind.IMAGE_MISMATCH,
                },
                VolumeErrorKind.IMAGE_MISMATCH,
            ),
        ],
    )
    def test_the_sentinel_an_absent_drive_left_mounted_is_not_enough(
        self,
        state: dict[str, Any],
        error: VolumeErrorKind,
    ) -> None:
        diag = self._diag(mounted=True, sentinel_exists=True, **state)
        image = DiskImageMountConfig(image="/Volumes/usb/docs.dmg")
        assert _volume_errors(diag, image) == [error]

    def test_fstab_mismatch_when_path_declared_no_fstab(self) -> None:
        errors = _volume_errors(
            self._diag(
                device_present=True,
                has_fstab_entry=False,
                mounted=False,
            ),
            _encrypted_mount(),
        )
        assert VolumeErrorKind.FSTAB_MOUNTPOINT_MISMATCH in errors

    def test_fstab_is_not_blamed_for_a_drive_that_is_where_nbkp_looks(self) -> None:
        """Regression: a run blamed it for a volume without a declared path."""
        path = "/run/media/backup/usb"
        volume = LocalVolume(slug="usb", path=path, mount=_encrypted_mount())
        status = VolumeStatus.from_diagnostics(
            VolumeSlug("usb"),
            volume,
            _active_ssh_endpoint_status(),
            self._diag(has_fstab_entry=False, mounted=True, effective_path=path),
        )
        assert status.errors == [VolumeErrorKind.SENTINEL_NOT_FOUND]

    def test_device_present_unmounted_emits_volume_not_mounted(self) -> None:
        errors = _volume_errors(
            self._diag(device_present=True, has_fstab_entry=True, mounted=False),
            _encrypted_mount(),
        )
        assert VolumeErrorKind.VOLUME_NOT_MOUNTED in errors
        assert VolumeErrorKind.DEVICE_NOT_PRESENT not in errors

    def test_sentinel_missing_when_mounted_falls_back_to_sentinel(self) -> None:
        errors = _volume_errors(
            self._diag(device_present=True, has_fstab_entry=True, mounted=True),
            _encrypted_mount(),
        )
        assert VolumeErrorKind.SENTINEL_NOT_FOUND in errors

    def test_no_mount_config_falls_back_to_sentinel(self) -> None:
        errors = _volume_errors(self._diag(), None)
        assert VolumeErrorKind.SENTINEL_NOT_FOUND in errors

    def test_sentinel_present_no_errors(self) -> None:
        diag = VolumeDiagnostics(capabilities=_base_caps(sentinel_exists=True))
        assert _volume_errors(diag, _encrypted_mount()) == []


class TestVolumeStatusFromDiagnostics:
    def test_all_checks_pass_active(self) -> None:
        diag = VolumeDiagnostics(capabilities=_base_caps())
        status = VolumeStatus.from_diagnostics(
            VolumeSlug("encrypted"),
            _encrypted_vol(),
            _active_ssh_endpoint_status(),
            diag,
        )
        assert status.active

    def test_not_authorized_upgrades_volume_not_mounted(self) -> None:
        caps = _base_caps(
            sentinel_exists=False,
            device_present=True,
            unlocked=False,
            mounted=None,
            mount_failure_reason=MountFailureKind.NOT_AUTHORIZED,
        )
        diag = VolumeDiagnostics(capabilities=caps)
        status = VolumeStatus.from_diagnostics(
            VolumeSlug("encrypted"),
            _encrypted_vol(),
            _active_ssh_endpoint_status(),
            diag,
        )
        assert VolumeErrorKind.POLKIT_RULES_MISSING in status.errors
        assert VolumeErrorKind.SENTINEL_NOT_FOUND not in status.errors

    def test_no_mount_config_no_mount_errors(self) -> None:
        caps = _base_caps(sentinel_exists=True)
        vol = LocalVolume(slug="plain", path="/mnt/plain")
        diag = VolumeDiagnostics(capabilities=caps)
        status = VolumeStatus.from_diagnostics(
            VolumeSlug("plain"),
            vol,
            _active_ssh_endpoint_status(),
            diag,
        )
        assert not status.errors

    def test_device_not_present_emits_device_error(self) -> None:
        caps = _base_caps(sentinel_exists=False, device_present=False, mounted=None)
        diag = VolumeDiagnostics(capabilities=caps)
        status = VolumeStatus.from_diagnostics(
            VolumeSlug("encrypted"),
            _encrypted_vol(),
            _active_ssh_endpoint_status(),
            diag,
        )
        assert VolumeErrorKind.DEVICE_NOT_PRESENT in status.errors


class TestFormatMountStatus:
    def test_none_caps_returns_empty(self) -> None:
        assert format_mount_status(None, _encrypted_mount()) == Text("")

    def test_none_config_returns_empty(self) -> None:
        mc = _base_mount_caps(device_present=True, mounted=True)
        assert format_mount_status(mc, None) == Text("")

    def test_encrypted_all_true(self) -> None:
        mc = _base_mount_caps(device_present=True, unlocked=True, mounted=True)
        result = format_mount_status(mc, _encrypted_mount())
        assert "✓device" in result
        assert "✓unlocked" in result
        assert "✓mounted" in result

    def test_encrypted_device_absent_cascades_luks_to_warning(self) -> None:
        mc = _base_mount_caps(device_present=False, unlocked=False, mounted=False)
        result = format_mount_status(mc, _encrypted_mount())
        assert "⚠device" in result
        assert "⚠unlocked" in result
        assert "⚠mounted" in result

    def test_encrypted_device_present_luks_probe_only_is_warning(self) -> None:
        mc = _base_mount_caps(device_present=True, unlocked=False, mounted=False)
        result = format_mount_status(mc, _encrypted_mount())
        assert "✓device" in result
        assert "⚠unlocked" in result
        assert "⚠mounted" in result

    def test_encrypted_device_present_unlock_failed_is_fatal(self) -> None:
        mc = _base_mount_caps(
            device_present=True,
            unlocked=False,
            mounted=None,
            mount_failure_reason=MountFailureKind.UNLOCK_FAILED,
        )
        result = format_mount_status(mc, _encrypted_mount())
        assert "✓device" in result
        assert "✗unlocked" in result

    def test_mount_failed_renders_mounted_as_fatal(self) -> None:
        mc = _base_mount_caps(
            device_present=True,
            unlocked=True,
            mounted=False,
            mount_failure_reason=MountFailureKind.MOUNT_FAILED,
        )
        result = format_mount_status(mc, _encrypted_mount())
        assert "✓device" in result
        assert "✓unlocked" in result
        assert "✗mounted" in result

    def test_unencrypted_no_luks_column(self) -> None:
        mc = _base_mount_caps(device_present=True, mounted=True)
        result = format_mount_status(mc, _unencrypted_mount())
        assert "unlocked" not in result
        assert "✓device" in result
        assert "✓mounted" in result

    def test_not_probed_items_omitted(self) -> None:
        mc = _base_mount_caps(device_present=None, mounted=None)
        result = format_mount_status(mc, _unencrypted_mount())
        assert "device" not in result
        assert "mounted" not in result
