"""Compact the disk images of a config on demand, one after the other."""

from collections.abc import Callable
from dataclasses import dataclass

from nbkp.config import Config, DiskImageMountConfig, LocalVolume, Volume, VolumeSlug
from nbkp.credentials import CredentialFn
from nbkp.mountengine.diskimage.compaction import compact_image, find_obstacle
from nbkp.mountengine.macos import RunFn, bind_run
from nbkp.mountengine.results import CompactResult
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume

# Somebody is waiting for this one, and no backup is.
_TIMEOUT_S = 3600


@dataclass(frozen=True)
class CompactTarget:
    """A volume whose disk image is to be compacted."""

    volume: Volume
    mount: DiskImageMountConfig


@dataclass(frozen=True)
class VolumeCompaction:
    """What came of compacting the disk image of a volume."""

    volume_slug: VolumeSlug
    result: CompactResult


def disk_image_volumes(config: Config) -> list[VolumeSlug]:
    """Return the volumes that are in a disk image of this Mac."""
    return [
        slug
        for slug, volume in config.volumes.items()
        if isinstance(volume.mount, DiskImageMountConfig)
    ]


def find_compact_targets(
    config: Config,
    names: list[VolumeSlug] | None = None,
) -> list[CompactTarget]:
    """
    Return the volumes whose disk image to compact, one for each image.

    Without *names*, those whose image can be. A volume that is in no disk image is left
    out, also when *names* has it.
    """
    targets = [
        CompactTarget(volume, volume.mount)
        for slug, volume in config.volumes.items()
        if isinstance(volume, LocalVolume)
        and isinstance(volume.mount, DiskImageMountConfig)
        and (volume.mount.is_compactable if names is None else slug in names)
    ]
    first_by_image = {t.mount.image: t for t in reversed(targets)}
    return [t for t in targets if first_by_image[t.mount.image] is t]


def plan_compactions(
    targets: list[CompactTarget],
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> list[VolumeCompaction]:
    """Return what would come of compacting each, changing nothing."""
    return [
        VolumeCompaction(
            target.volume.slug,
            find_obstacle(target.mount, _bind(target, run))
            or CompactResult(target.mount.image),
        )
        for target in targets
    ]


def compact_images(
    targets: list[CompactTarget],
    passphrase_fn: CredentialFn,
    *,
    on_start: Callable[[VolumeSlug], None],
    on_end: Callable[[VolumeCompaction], None],
    run: VolumeCommandRunner = run_on_volume,
) -> list[VolumeCompaction]:
    """Compact each image that is not in use. One that fails stops no other."""

    def compact_one(target: CompactTarget) -> VolumeCompaction:
        on_start(target.volume.slug)
        compaction = VolumeCompaction(
            target.volume.slug,
            compact_image(
                target.mount,
                passphrase_fn,
                _bind(target, run),
                timeout_s=_TIMEOUT_S,
            ),
        )
        on_end(compaction)
        return compaction

    return [compact_one(target) for target in targets]


def _bind(target: CompactTarget, run: VolumeCommandRunner) -> RunFn:
    return bind_run(target.volume, {}, run)
