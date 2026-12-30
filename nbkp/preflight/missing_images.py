"""
Tells a disk image that is gone from its drive from one whose drive is not there.

The second is expected of a removable drive, and only skips the syncs. The first is not:
nobody unplugged anything, so the file was moved, renamed or deleted.
"""

from collections.abc import Mapping

from nbkp.config import Config, Volume, VolumeSlug, holders
from nbkp.disks import MountCapabilities, MountObservation
from nbkp.preflight.status.volume import VolumeErrorKind, VolumeStatus


def with_images_gone_from_their_volume(
    statuses: Mapping[VolumeSlug, VolumeStatus],
    config: Config,
    observations: Mapping[VolumeSlug, MountObservation],
) -> dict[VolumeSlug, VolumeStatus]:
    """
    Return *statuses* where a missing image whose volume is mounted is an error.

    *observations* say what the run mounted, and the statuses what preflight saw. A
    volume that neither knows is not taken for mounted.
    """
    known = holders(config.volumes)

    def is_gone(slug: VolumeSlug) -> bool:
        return bool(known[slug]) and all(
            _is_mounted(holder, config.volumes[holder], statuses, observations)
            for holder in known[slug]
        )

    return {
        slug: status.model_copy(
            update={
                "errors": [
                    VolumeErrorKind.IMAGE_NOT_ON_VOLUME
                    if error is VolumeErrorKind.IMAGE_NOT_FOUND
                    else error
                    for error in status.errors
                ],
            },
        )
        if VolumeErrorKind.IMAGE_NOT_FOUND in status.errors and is_gone(slug)
        else status
        for slug, status in statuses.items()
    }


def _is_mounted(
    slug: VolumeSlug,
    volume: Volume,
    statuses: Mapping[VolumeSlug, VolumeStatus],
    observations: Mapping[VolumeSlug, MountObservation],
) -> bool:
    """Return whether *volume* is known to be where the config says, and plugged in."""
    observed = observations.get(slug) or _seen_by_preflight(statuses.get(slug))
    # Without its device, what is still mounted is all that a pulled out drive left.
    return (
        observed is not None
        and observed.device_present is True
        and observed.mounted is True
        and (volume.path is None or observed.effective_path == volume.path)
    )


def _seen_by_preflight(status: VolumeStatus | None) -> MountCapabilities | None:
    return (
        status.diagnostics.capabilities.mount
        if status is not None
        and status.diagnostics is not None
        and status.diagnostics.capabilities is not None
        else None
    )
