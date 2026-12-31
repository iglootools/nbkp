"""Tests for nbkp.config.protocol.image_holders: what a disk image is on."""

import pytest
from pydantic import ValidationError

from nbkp.config import (
    Config,
    ConfigValidationErrorKind,
    FscryptMountConfig,
    GocryptfsMountConfig,
    LocalVolume,
    RemoteVolume,
    SshEndpoint,
    SyncEndpoint,
    SyncEndpointSlug,
    UdisksMountConfig,
    Volume,
    VolumeSlug,
    holders,
    possible_holders,
    with_holders,
)

_K = ConfigValidationErrorKind
_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_DRIVE = UdisksMountConfig(device_uuid=_UUID)


def _image(
    slug: str,
    image: str,
    path: str | None = None,
    on: str | None = None,
) -> LocalVolume:
    mount = UdisksMountConfig(image=image, device_uuid=_UUID, on_volume=on)
    return LocalVolume(slug=slug, path=path, mount=mount)


_DOCS = _image("docs", "/mnt/usb/docs.img")
_USB = LocalVolume(slug="usb", path="/mnt/usb", mount=_DRIVE)


def _config(*volumes: Volume) -> Config:
    return Config(
        ssh_endpoints={"nas": SshEndpoint(slug="nas", host="nas.local")},
        volumes={volume.slug: volume for volume in volumes},
    )


def _needs(*volumes: Volume) -> set[str]:
    """Return what must be mounted for ``docs``, other than itself."""
    return {*with_holders(_config(*volumes).volumes, [VolumeSlug("docs")])} - {"docs"}


def test_what_can_hold_an_image_when_no_path_tells() -> None:
    found_later = LocalVolume(slug="found-later", mount=_DRIVE)
    outer = _image("outer", "/srv/outer.img")
    volumes = _config(_DOCS, found_later, outer).volumes
    docs = VolumeSlug("docs")
    assert holders(volumes)[docs] == []
    assert possible_holders(volumes)[docs] == ["found-later", "outer"]

    with_path = _config(_DOCS, found_later, _USB).volumes
    assert possible_holders(with_path)[docs] == []


def test_on_volume_says_what_holds_an_image() -> None:
    usb, other = (LocalVolume(slug=slug, mount=_DRIVE) for slug in ("usb", "other"))
    outer = _image("outer", "/run/media/me/usb/outer.img", on="usb")
    docs = _image("docs", "/run/media/me/outer/docs.img", on="outer")
    config = _config(docs, other, outer, usb)
    assert with_holders(config.volumes, [docs.slug]) == {"usb", "outer", "docs"}
    assert not any(possible_holders(config.volumes).values())


@pytest.mark.parametrize("on", [None, "usb"])
def test_an_encrypted_folder_is_on_a_volume_as_an_image_is(on: str | None) -> None:
    folder = "/mnt/usb/docs" if on is None else "/run/media/me/usb/docs"
    docs = LocalVolume(
        slug="docs",
        path="/mnt/docs",
        mount=GocryptfsMountConfig(
            encrypted_dir=folder,
            on_volume=on,
            passphrase_id="docs",
        ),
    )
    assert _needs(docs, _USB) == {"usb"}


@pytest.mark.parametrize("on", [None, "usb"])
def test_a_folder_of_fscrypt_is_on_a_volume_too(on: str | None) -> None:
    docs = LocalVolume(
        slug="docs",
        path="/mnt/usb/docs" if on is None else "/run/media/me/usb/docs",
        mount=FscryptMountConfig(on_volume=on, passphrase_id="docs"),
    )
    assert _needs(docs, _USB) == {"usb"}


@pytest.mark.parametrize(
    ("volume", "kind"),
    [
        (
            _image("docs", "/a.img", on="gone"),
            _K.UNKNOWN_REFERENCE,
        ),
        (
            _image("docs", "/a.img", on="docs"),
            _K.CIRCULAR_IMAGES,
        ),
        (
            _image("docs", "/a.img", on="far"),
            _K.ON_VOLUME_OF_OTHER_HOST,
        ),
    ],
)
def test_on_volume_must_make_sense(
    volume: LocalVolume,
    kind: ConfigValidationErrorKind,
) -> None:
    far = RemoteVolume(slug="far", ssh_endpoint="nas", path="/far", mount=_DRIVE)
    with pytest.raises(ValidationError) as excinfo:
        _config(volume, far)
    assert [e["type"] for e in excinfo.value.errors()] == [kind]


def test_a_drive_has_no_on_volume() -> None:
    with pytest.raises(ValidationError) as excinfo:
        UdisksMountConfig(device_uuid=_UUID, on_volume="usb")
    [error] = excinfo.value.errors()
    assert error["type"] == _K.ON_VOLUME_WITHOUT_IMAGE


@pytest.mark.parametrize(
    "other",
    [
        LocalVolume(slug="other", path="/mnt/usb"),
        LocalVolume(slug="other", path="/mnt/usb2", mount=_DRIVE),
        LocalVolume(slug="other", path="/mnt/us", mount=_DRIVE),
        RemoteVolume(
            slug="other",
            ssh_endpoint="nas",
            path="/mnt/usb",
            mount=_DRIVE,
        ),
        RemoteVolume(slug="other", ssh_endpoint="nas", mount=_DRIVE),
        _image("other", "/srv/other.img"),
    ],
    ids=["not-mounted", "beside", "prefix", "other-host", "unknown-there", "image"],
)
def test_other_volumes_are_not_needed(other: Volume) -> None:
    assert _needs(_DOCS, other) == set()


def test_what_an_image_is_on_goes_down_to_the_drive() -> None:
    outer = _image("outer", "/mnt/usb/outer.img", "/mnt/outer")
    inner = _image("inner", "/mnt/outer/inner.img")
    volumes = _config(inner, outer, _USB, _image("elsewhere", "/srv/a.img")).volumes
    assert with_holders(volumes, [inner.slug]) == {"usb", "outer", "inner"}
    assert with_holders(volumes, [_USB.slug]) == {"usb"}


def test_images_on_each_other_are_refused() -> None:
    with pytest.raises(ValidationError) as excinfo:
        _config(
            _image("a", "/mnt/b/a.img", "/mnt/a"),
            _image("b", "/mnt/a/b.img", "/mnt/b"),
        )

    [error] = excinfo.value.errors()
    assert error["type"] == _K.CIRCULAR_IMAGES
    assert set(error["ctx"]["cycle"]) == {"a", "b"}


def test_an_image_can_be_mounted_over_where_it_is() -> None:
    assert _needs(_image("docs", "/mnt/usb/docs.img", "/mnt/usb")) == set()


def test_the_drive_of_an_image_in_use_is_in_use() -> None:
    spare = LocalVolume(slug="spare", path="/mnt/spare", mount=_DRIVE)
    config = _config(_DOCS, _USB, spare).model_copy(
        update={
            "sync_endpoints": {
                SyncEndpointSlug("ep"): SyncEndpoint(slug="ep", volume="docs"),
            },
        },
    )
    assert config.orphan_volumes() == ["spare"]
