"""Tests for nbkp.disks.mount_order: a disk image comes after what it is on."""

from itertools import permutations

from nbkp.config import Config, LocalVolume, UdisksMountConfig, Volume, VolumeSlug
from nbkp.disks.mount_order import with_images_on_them
from nbkp.disks.selection import lifecycle_volumes

_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"
_DRIVE = UdisksMountConfig(device_uuid=_UUID)


def _image(slug: str, image: str, path: str | None = None) -> LocalVolume:
    mount = UdisksMountConfig(image=image, device_uuid=_UUID)
    return LocalVolume(slug=slug, path=path, mount=mount)


_DOCS = _image("docs", "/mnt/usb/docs.img")
_USB = LocalVolume(slug="usb", path="/mnt/usb", mount=_DRIVE)


def _config(*volumes: Volume) -> Config:
    return Config(volumes={volume.slug: volume for volume in volumes})


def test_every_image_comes_after_what_it_is_on() -> None:
    outer = _image("outer", "/mnt/usb/outer.img", "/mnt/outer")
    inner = _image("inner", "/mnt/outer/inner.img")
    for volumes in permutations([_USB, outer, inner, _DOCS]):
        order: list[str] = [
            slug for slug, *_ in lifecycle_volumes(_config(*volumes), {})
        ]
        assert sorted(order) == ["docs", "inner", "outer", "usb"]
        assert order.index("usb") < order.index("outer") < order.index("inner")
        assert order.index("usb") < order.index("docs")

        umounting = lifecycle_volumes(_config(*volumes), {}, mounting=False)
        assert [slug for slug, *_ in umounting] == order[::-1]


def test_unmounting_goes_by_where_volumes_are_mounted() -> None:
    usb = LocalVolume(slug="usb", mount=_DRIVE)
    for volumes in permutations([usb, _DOCS]):
        umounting = lifecycle_volumes(
            _config(*volumes),
            {},
            mounting=False,
            mounted=_config(_DOCS, _USB),
        )
        assert [slug for slug, *_ in umounting] == ["docs", "usb"]


def test_the_images_on_a_volume() -> None:
    outer = _image("outer", "/mnt/usb/outer.img", "/mnt/outer")
    inner = _image("inner", "/mnt/outer/inner.img")
    elsewhere = _image("elsewhere", "/srv/a.img")
    volumes = _config(inner, elsewhere, outer, _USB).volumes

    def unmounted_with(slug: str) -> set[str]:
        return {*with_images_on_them(volumes, [VolumeSlug(slug)])}

    assert unmounted_with("usb") == {"usb", "outer", "inner"}
    assert unmounted_with("inner") == {"inner"}
