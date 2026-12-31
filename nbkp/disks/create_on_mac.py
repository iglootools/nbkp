"""Which volumes of the config are still to be created on this Mac, and the script."""

from collections.abc import Collection, Sequence
from functools import partial
from pathlib import PurePath

from nbkp.config import (
    ApfsMountConfig,
    Config,
    DiskImageMountConfig,
    VeraCryptMountConfig,
    Volume,
    VolumeSlug,
)
from nbkp.disks.create import read_image
from nbkp.disks.creation import CREATABLE, Creation, CreationKind
from nbkp.disks.probing import ProbeProblem, probe_drive
from nbkp.disks.selection import lifecycle_volumes
from nbkp.mountengine.macos_create import (
    APFS,
    IMAGE_TYPES,
    NewMacImage,
    NewMacVolume,
    generate_mac_create_script,
    new_path_of,
)
from nbkp.mountengine.udisks.drive import DiskState
from nbkp.mountengine.udisks.drive_layout import CreationProblem, CreationProblemKind
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints

type _ImageMount = DiskImageMountConfig | VeraCryptMountConfig
type _InImage = tuple[Volume, _ImageMount]


def plan_mac_creation(
    config: Config,
    resolved: ResolvedEndpoints,
    names: list[VolumeSlug] | None = None,
    destroy_data: Collection[VolumeSlug] = (),
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> list[Creation]:
    """Return what can be created of the volumes of this Mac, changing nothing."""
    chosen = {slug for slug, _, _ in lifecycle_volumes(config, resolved, names)}
    planned = [
        *(
            creation
            for image in _images(config, resolved)
            for creation in _plan_image(image, chosen, resolved, run)
        ),
        *(
            _plan_apfs(volume, mount, destroy_data)
            for volume, mount in _apfs_volumes(config, resolved)
        ),
    ]
    order = list(config.volumes)
    return sorted(
        (creation for creation in planned if creation.volume_slug in chosen),
        key=lambda creation: order.index(creation.volume_slug),
    )


def mac_creation_script(
    config: Config,
    resolved: ResolvedEndpoints,
    plan: Sequence[Creation],
) -> str | None:
    """Return the script that creates what *plan* says can be, ``None`` for nothing."""
    kinds = {c.volume_slug: c.kind for c in plan if c.kind in CREATABLE}
    images = [
        _new_image(image)
        for image in _images(config, resolved)
        if image[0][0].slug in kinds
    ]
    volumes = [
        NewMacVolume(
            volume.slug,
            _label(volume, mount),
            mount.passphrase_id is not None,
            destroy_data=kinds[volume.slug] is CreationKind.HOLDS_DATA,
        )
        for volume, mount in _apfs_volumes(config, resolved)
        if volume.slug in kinds
    ]
    return generate_mac_create_script(images, volumes) if images or volumes else None


def _apfs_volumes(
    config: Config,
    resolved: ResolvedEndpoints,
) -> list[tuple[Volume, ApfsMountConfig]]:
    return [
        (volume, mount)
        for _, volume, mount in lifecycle_volumes(config, resolved, None)
        if isinstance(mount, ApfsMountConfig)
    ]


def _images(config: Config, resolved: ResolvedEndpoints) -> list[list[_InImage]]:
    """Return the volumes that are in images, those of the same image together."""
    images = dict[PurePath, list[_InImage]]()
    for _, volume, mount in lifecycle_volumes(config, resolved, None):
        if isinstance(mount, DiskImageMountConfig | VeraCryptMountConfig):
            images.setdefault(PurePath(mount.image), []).append((volume, mount))
    return list(images.values())


def _plan_apfs(
    volume: Volume,
    mount: ApfsMountConfig,
    destroy_data: Collection[VolumeSlug],
) -> Creation:
    """Return what can be done of a volume on a drive, which the script asks for."""
    match mount.is_set_up, volume.slug in destroy_data:
        case True, _:
            return Creation(volume.slug, CreationKind.EXISTS)
        case _, True:
            return Creation(volume.slug, CreationKind.HOLDS_DATA)
        case _:
            return Creation(volume.slug, CreationKind.READY)


def _plan_image(
    image: list[_InImage],
    chosen: Collection[VolumeSlug],
    resolved: ResolvedEndpoints,
    run: VolumeCommandRunner,
) -> list[Creation]:
    """Return what can be created of the volumes of one image, all or none of them."""
    slugs = [volume.slug for volume, _ in image]
    volume, mount = image[0]
    state = probe_drive(
        volume,
        partial(
            read_image,
            volume,
            mount.image,
            new_path_of(mount.image),
            resolved,
            run=run,
        ),
    )
    problem = _problem(image)

    def kind() -> CreationKind:
        match state:
            case ProbeProblem():
                return CreationKind.NOT_READ
            case DiskState(exists=True):
                return CreationKind.EXISTS
            case _ if problem is not None:
                return CreationKind.INCOMPLETE
            case DiskState(attached=False):
                return CreationKind.NOT_ATTACHED
            case _ if not set(slugs) <= set(chosen):
                return CreationKind.NOT_ALL_CHOSEN
            case DiskState(unfinished=True):
                return CreationKind.UNFINISHED
            case _:
                return CreationKind.READY

    found = kind()
    return [
        Creation(
            slug,
            found,
            problem=state
            if isinstance(state, ProbeProblem)
            else problem
            if found is CreationKind.INCOMPLETE
            else None,
            others=tuple(s for s in slugs if s != slug and s not in chosen)
            if found is CreationKind.NOT_ALL_CHOSEN
            else tuple(s for s in slugs if s != slug),
        )
        for slug in slugs
    ]


def _problem(image: list[_InImage]) -> CreationProblem | None:
    mounts = [mount for _, mount in image]
    suffix = PurePath(mounts[0].image).suffix
    not_apfs = {
        _filesystem(mount)
        for mount in mounts
        if _encrypts_volume(mount) and _filesystem(mount) != APFS
    }
    if not _has_sizes(mounts):
        return CreationProblem(CreationProblemKind.NO_SIZE)
    elif isinstance(mounts[0], VeraCryptMountConfig):
        return None
    elif suffix not in IMAGE_TYPES:
        return CreationProblem(
            CreationProblemKind.UNSUPPORTED_IMAGE,
            ", ".join(IMAGE_TYPES),
        )
    elif not_apfs:
        return CreationProblem(CreationProblemKind.ENCRYPTED_NOT_APFS, min(not_apfs))
    else:
        return None


def _new_image(image: list[_InImage]) -> NewMacImage:
    mounts = [mount for _, mount in image]
    first = mounts[0]
    return NewMacImage(
        path=first.image,
        volumes=tuple(
            NewMacVolume(
                volume.slug,
                _label(volume, mount),
                _encrypts_volume(mount),
                filesystem=_filesystem(mount),
                size_mib=_size_mib(mount) or 0,
            )
            for volume, mount in image
        ),
        is_encrypted=first.passphrase_id is not None,
        is_veracrypt=isinstance(first, VeraCryptMountConfig),
        pim=(first.pim or 0) if isinstance(first, VeraCryptMountConfig) else 0,
    )


def _filesystem(mount: _ImageMount) -> str:
    return mount.drive.filesystem if mount.drive is not None else APFS


def _size_mib(mount: _ImageMount) -> int | None:
    return mount.drive.size_mib if mount.drive is not None else None


def _has_sizes(mounts: Sequence[_ImageMount]) -> bool:
    """Return whether each partition has a size. One will do for all of the APFS."""
    shared = [_size_mib(m) for m in mounts if _filesystem(m) == APFS]
    own = [_size_mib(m) for m in mounts if _filesystem(m) != APFS]
    return None not in own and (not shared or any(shared))


def _encrypts_volume(mount: _ImageMount) -> bool:
    """Return whether the volume in the image has a passphrase of its own."""
    return (
        isinstance(mount, DiskImageMountConfig)
        and mount.volume_passphrase_id is not None
    )


def _label(volume: Volume, mount: ApfsMountConfig | _ImageMount) -> str:
    """Return the name that macOS is to show."""
    drive = mount.drive
    label = drive.filesystem_label if drive is not None else None
    return label if label is not None else volume.slug
