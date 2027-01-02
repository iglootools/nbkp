"""
Which volume holds the disk image of which, as far as the config tells.

Or the encrypted folder, which is on another volume in the same way.

A holder is known from ``on-volume``, or from the ``path`` that the image is under. An
image can be on a volume that is in an image itself, so this goes down to any depth.
"""

from collections.abc import Collection, Mapping
from pathlib import PurePosixPath

from nbkp.config.protocol.slugs import VolumeSlug
from nbkp.config.protocol.volume import (
    Volume,
    endpoint_of,
    image_location,
    on_volume_of,
    volume_uuid_of,
)

type Volumes = Mapping[VolumeSlug, Volume]


def holders(volumes: Volumes) -> dict[VolumeSlug, list[VolumeSlug]]:
    """Return the volumes that the disk image of each volume is known to be on."""
    return {slug: _holders_of(slug, volumes) for slug in volumes}


def _holders_of(slug: VolumeSlug, volumes: Volumes) -> list[VolumeSlug]:
    image = image_location(volumes[slug])
    declared = on_volume_of(volumes[slug])
    if declared is not None:
        return [declared]
    elif image is None:
        return []
    else:
        return [
            other
            for other in _others_mounted_there(slug, volumes)
            if (path := volumes[other].path) is not None
            and PurePosixPath(image.path).is_relative_to(path)
        ]


def possible_holders(volumes: Volumes) -> dict[VolumeSlug, list[VolumeSlug]]:
    """
    Return the volumes that could hold each disk image whose holder is not known.

    Those of its host whose mountpoint only mounting them tells.
    """
    return {
        slug: [
            other
            for other in _others_mounted_there(slug, volumes)
            if volumes[other].path is None
        ]
        if image_location(volumes[slug]) is not None and not known
        else []
        for slug, known in holders(volumes).items()
    }


def _others_mounted_there(slug: VolumeSlug, volumes: Volumes) -> list[VolumeSlug]:
    """Return the other volumes that nbkp mounts on the host of *slug*."""
    return [
        other
        for other, volume in volumes.items()
        if other != slug
        and volume.mount is not None
        and endpoint_of(volume) == endpoint_of(volumes[slug])
    ]


def is_identified(slug: VolumeSlug, volumes: Volumes) -> bool:
    """
    Return whether the config says which drive the volume *slug* is on.

    An image or an encrypted folder without a UUID is known by the volume that it is on,
    and by its path alone when it is on none of *volumes*.
    """
    seen = set[VolumeSlug]()
    while slug not in seen:
        seen.add(slug)
        volume = volumes[slug]
        if volume.mount is None:
            return False
        if volume_uuid_of(volume.mount) is not None:
            return True
        place = image_location(volume)
        if place is None:
            return False
        on = on_volume_of(volume) or _deepest_around(slug, place.path, volumes)
        if on is None:
            return True
        slug = on
    return False


def _deepest_around(slug: VolumeSlug, path: str, volumes: Volumes) -> VolumeSlug | None:
    """Return the volume of the host of *slug* whose path is the closest to *path*."""
    around = [
        (len(PurePosixPath(volume.path).parts), other)
        for other, volume in volumes.items()
        if other != slug
        and volume.path is not None
        and endpoint_of(volume) == endpoint_of(volumes[slug])
        and PurePosixPath(path).is_relative_to(volume.path)
    ]
    return max(around)[1] if around else None


def with_holders(
    volumes: Volumes,
    slugs: Collection[VolumeSlug],
) -> frozenset[VolumeSlug]:
    """Return *slugs* and all that their disk images are known to be on."""
    known = holders(volumes)
    needed = set[VolumeSlug]()
    left = set(slugs)
    # A loop, and not a recursion: it ends even when images are on each other.
    while left:
        needed |= left
        left = {holder for slug in left for holder in known[slug]} - needed
    return frozenset(needed)
