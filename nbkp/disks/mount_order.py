"""
In which order to mount volumes, for each disk image to come after what it is on.

The same goes for an encrypted folder.

That is all nbkp promises. The order in which a config lists its volumes means nothing,
so those that do not depend on each other can be mounted in any order, or in parallel.
"""

from collections.abc import Callable, Collection, Mapping, Sequence

from nbkp.config import (
    MountConfig,
    Volume,
    VolumeSlug,
    holders,
    image_location,
    possible_holders,
    with_holders,
)

type ManagedVolume = tuple[VolumeSlug, Volume, MountConfig]


def in_mount_order(volumes: Mapping[VolumeSlug, Volume]) -> list[VolumeSlug]:
    """
    Return the slugs of *volumes*, each after all that is known to hold it.

    It is one of the orders that work, and no caller may count on more.
    """
    known = holders(volumes)
    order: list[VolumeSlug] = []
    seen: set[VolumeSlug] = set()

    def visit(slug: VolumeSlug) -> None:
        # The config has no cycle, but where volumes are mounted could contradict it.
        if slug not in seen:
            seen.add(slug)
            for holder in known[slug]:
                visit(holder)
            order.append(slug)

    for slug in volumes:
        visit(slug)
    return order


def with_images_on_them(
    volumes: Mapping[VolumeSlug, Volume],
    slugs: Collection[VolumeSlug],
) -> list[VolumeSlug]:
    """
    Return *slugs*, and the volumes whose disk images are known to be on them.

    A drive cannot be unmounted while an image on it is attached.
    """
    return [s for s in volumes if not with_holders(volumes, [s]).isdisjoint(slugs)]


def next_to_mount(
    pending: Sequence[ManagedVolume],
    volumes: Mapping[VolumeSlug, Volume],
    is_there: Callable[[Volume, str], bool],
) -> ManagedVolume:
    """
    Return one of *pending* that can be mounted now, or the best there is.

    An image that could be on another one of them waits until *is_there* finds its file,
    or nothing else is left.
    """
    left = {slug for slug, _, _ in pending}
    known, possible = holders(volumes), possible_holders(volumes)
    # A cycle is a config error, so there is always one.
    free = [volume for volume in pending if left.isdisjoint(known[volume[0]])]
    sure = (volume for volume in free if left.isdisjoint(possible[volume[0]]))
    found = (
        volume
        for volume in free
        if (image := image_location(volume[1])) is not None
        and is_there(volume[1], image.path)
    )
    return next(sure, None) or next(found, None) or free[0]
