"""Tests for telling an image that is gone from one whose drive is not there."""

import pytest

from nbkp.config import Config, LocalVolume, UdisksMountConfig, VolumeSlug
from nbkp.disks import MountCapabilities, MountObservation
from nbkp.preflight.missing_images import with_images_gone_from_their_volume
from nbkp.preflight.status.ssh import SshEndpointDiagnostics, SshEndpointStatus
from nbkp.preflight.status.volume import (
    VolumeCapabilities,
    VolumeDiagnostics,
    VolumeErrorKind,
    VolumeStatus,
)

_DOCS = VolumeSlug("docs")
_USB = VolumeSlug("usb")
_MOUNTED = MountObservation(
    device_present=True,
    mounted=True,
    effective_path="/mnt/usb",
)


def _config(image: str = "/mnt/usb/docs.img", on_volume: str | None = None) -> Config:
    volumes = [
        LocalVolume(
            slug=_DOCS,
            mount=UdisksMountConfig(
                image=image,
                on_volume=on_volume,
                device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
            ),
        ),
        LocalVolume(
            slug=_USB,
            path="/mnt/usb",
            mount=UdisksMountConfig(device_uuid="aaaaaaaa-1111-2222-3333-444455556666"),
        ),
    ]
    return Config(volumes={volume.slug: volume for volume in volumes})


def _status(
    config: Config,
    slug: VolumeSlug,
    *errors: VolumeErrorKind,
    mount: MountCapabilities | None = None,
) -> VolumeStatus:
    return VolumeStatus(
        slug=slug,
        config=config.volumes[slug],
        ssh_endpoint_status=SshEndpointStatus(
            slug="localhost",
            diagnostics=SshEndpointDiagnostics(),
            errors=[],
        ),
        diagnostics=VolumeDiagnostics(
            capabilities=VolumeCapabilities(
                sentinel_exists=False,
                is_btrfs_filesystem=False,
                hardlink_supported=True,
                reflink_supported=False,
                btrfs_user_subvol_rm=False,
                mount=mount,
            ),
        ),
        errors=list(errors),
    )


def _errors(
    config: Config,
    observations: dict[VolumeSlug, MountObservation],
    error: VolumeErrorKind = VolumeErrorKind.IMAGE_NOT_FOUND,
) -> list[VolumeErrorKind]:
    statuses = {_DOCS: _status(config, _DOCS, error)}
    return with_images_gone_from_their_volume(statuses, config, observations)[
        _DOCS
    ].errors


def test_an_image_missing_from_a_mounted_volume_is_gone() -> None:
    errors = _errors(_config(), {_USB: _MOUNTED})
    assert errors == [VolumeErrorKind.IMAGE_NOT_ON_VOLUME]


def test_the_volume_can_be_named_in_the_config() -> None:
    config = _config("/run/media/me/usb/docs.img", on_volume="usb")
    errors = _errors(config, {_USB: _MOUNTED})
    assert errors == [VolumeErrorKind.IMAGE_NOT_ON_VOLUME]


@pytest.mark.parametrize(
    "observation",
    [
        None,
        MountObservation(device_present=False, mounted=False),
        # Pulled out: what is still mounted is no drive.
        MountObservation(
            device_present=False,
            mounted=True,
            effective_path="/mnt/usb",
        ),
        # Somewhere else, so the image is not looked for on it.
        MountObservation(
            device_present=True,
            mounted=True,
            effective_path="/run/media/me/usb",
        ),
    ],
)
def test_without_its_drive_it_is_only_not_found(
    observation: MountObservation | None,
) -> None:
    observations = {_USB: observation} if observation is not None else {}
    errors = _errors(_config(), observations)
    assert errors == [VolumeErrorKind.IMAGE_NOT_FOUND]


def test_nothing_is_known_of_an_image_outside_the_volumes_of_the_config() -> None:
    errors = _errors(_config("/media/other/docs.img"), {_USB: _MOUNTED})
    assert errors == [VolumeErrorKind.IMAGE_NOT_FOUND]


def test_other_errors_stay() -> None:
    unreadable = VolumeErrorKind.IMAGE_UNREADABLE
    assert _errors(_config(), {_USB: _MOUNTED}, unreadable) == [unreadable]


def test_what_preflight_saw_counts_when_nothing_was_mounted() -> None:
    config = _config()
    statuses = {
        _DOCS: _status(config, _DOCS, VolumeErrorKind.IMAGE_NOT_FOUND),
        _USB: _status(
            config,
            _USB,
            mount=MountCapabilities(
                device_present=True,
                mounted=True,
                effective_path="/mnt/usb",
            ),
        ),
    }
    found = with_images_gone_from_their_volume(statuses, config, {})
    assert found[_DOCS].errors == [VolumeErrorKind.IMAGE_NOT_ON_VOLUME]
    assert found[_USB] is statuses[_USB]
