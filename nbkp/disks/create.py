"""Which drives and images of the config are to be created, and the scripts for it."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum, auto
from functools import partial
from pathlib import PurePosixPath

from nbkp.config import Config, SshEndpointSlug, UdisksMountConfig, Volume, VolumeSlug
from nbkp.disks.probing import (
    ProbeProblem,
    by_host,
    host_of,
    linux_volumes,
    probe_drive,
)
from nbkp.mountengine.comparison import BlockDevice
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.udisks.drive import DiskState, read_disk
from nbkp.mountengine.udisks.drive_create import (
    NEW_IMAGE_SUFFIX,
    NewDrive,
    generate_create_script,
)
from nbkp.mountengine.udisks.drive_layout import (
    CreationProblem,
    CreationProblemKind,
    DiskLayout,
    NewVolume,
    creation_problem,
    lay_out,
)
from nbkp.remote.dispatch import VolumeCommandRunner, run_on_volume
from nbkp.remote.endpoints import ResolvedEndpoints


class CreationKind(StrEnum):
    """Whether a drive can be created and, if not, why."""

    EXISTS = auto()
    READY = auto()
    """Its disk is attached, and holds nothing that is recognized."""
    UNFINISHED = auto()
    """The script was stopped before the drive was done, and starts it over."""
    HOLDS_DATA = auto()
    """Its disk holds something, and may be erased."""
    WOULD_DESTROY_DATA = auto()
    """Its disk holds something, and nobody said that it may be erased."""
    NOT_ALL_CHOSEN = auto()
    """Other volumes are on the same disk, and are to be created with it."""
    PARTLY_THERE = auto()
    """Other volumes on the same disk are there already."""
    INCOMPLETE = auto()
    """The config does not say all it takes."""
    NOT_ATTACHED = auto()
    """There is no such disk, or no folder to put the disk image in."""
    NOT_READ = auto()


CREATABLE = frozenset(
    {CreationKind.READY, CreationKind.UNFINISHED, CreationKind.HOLDS_DATA},
)
"""The drives that the script creates."""


@dataclass(frozen=True)
class Creation:
    """What ``disks create-script`` would do about one volume."""

    volume_slug: VolumeSlug
    kind: CreationKind
    problem: CreationProblem | ProbeProblem | None = None
    """Why not, for ``INCOMPLETE`` and ``NOT_READ``."""
    contents: tuple[BlockDevice, ...] = ()
    """What the disk holds that is recognized."""
    others: tuple[str, ...] = ()
    """The other volumes on the same disk. For ``PARTLY_THERE``, those that are."""


type _Drive = tuple[Volume, UdisksMountConfig]


def plan_creation(
    config: Config,
    resolved: ResolvedEndpoints,
    names: list[VolumeSlug] | None = None,
    destroy_data: Collection[str] = (),
    *,
    run: VolumeCommandRunner = run_on_volume,
) -> list[Creation]:
    """Return what can be created of the drives and images, changing nothing."""
    chosen = linux_volumes(config, resolved, names)
    slugs = {volume.slug for volume, _ in chosen}
    return [
        creation
        for disk in _by_disk(linux_volumes(config, resolved), resolved)
        if any(volume.slug in slugs for volume, _ in disk)
        for creation in _plan_disk(disk, slugs, resolved, destroy_data, run=run)
        if creation.volume_slug in slugs
    ]


def creation_scripts(
    config: Config,
    resolved: ResolvedEndpoints,
    plan: Sequence[Creation],
    local_user: str,
) -> dict[SshEndpointSlug, str]:
    """Return, by host, the script that creates the drives of *plan* that can be."""
    kinds = {c.volume_slug: c.kind for c in plan if c.kind in CREATABLE}
    drives = [
        (
            disk[0][0],
            NewDrive(
                layout,
                destroy_data=kinds[disk[0][0].slug] is CreationKind.HOLDS_DATA,
            ),
        )
        for disk in _by_disk(linux_volumes(config, resolved, list(kinds)), resolved)
        if isinstance(layout := _lay_out(disk, resolved, local_user), DiskLayout)
    ]
    return {
        host: generate_create_script(there)
        for host, there in by_host(drives, resolved).items()
    }


def _by_disk(
    drives: Sequence[_Drive],
    resolved: ResolvedEndpoints,
) -> list[list[_Drive]]:
    """
    Group the volumes that the config says are on the same disk of the same host.

    Or in the same disk image.
    """
    disks = dict[tuple[str, str], list[_Drive]]()
    for volume, mount in drives:
        drive_disk = mount.drive.disk if mount.drive is not None else None
        disk = mount.image if mount.image is not None else drive_disk
        # Without its disk, a volume shares none that is known. No link has its slug.
        key = (host_of(volume, resolved), disk if disk is not None else volume.slug)
        disks.setdefault(key, []).append((volume, mount))
    return list(disks.values())


def _lay_out(
    disk: Sequence[_Drive],
    resolved: ResolvedEndpoints,
    local_user: str = "",
) -> DiskLayout | CreationProblem:
    return lay_out(
        [
            NewVolume(volume.slug, mount, _user_on(volume, resolved) or local_user)
            for volume, mount in disk
        ],
    )


def _user_on(volume: Volume, resolved: ResolvedEndpoints) -> str | None:
    endpoint = resolved.get(volume.slug)
    return endpoint.server.user if endpoint is not None else None


def _plan_disk(
    disk: Sequence[_Drive],
    chosen: Collection[str],
    resolved: ResolvedEndpoints,
    destroy_data: Collection[str],
    *,
    run: VolumeCommandRunner,
) -> list[Creation]:
    """Return what can be created of the volumes of one disk, all or none of them."""
    slugs = [volume.slug for volume, _ in disk]
    states = [
        probe_drive(
            volume,
            partial(read_disk, volume, mount, resolved, run=run)
            if mount.image is None
            else partial(
                read_image,
                volume,
                mount.image,
                f"{mount.image}{NEW_IMAGE_SUFFIX}",
                resolved,
                run=run,
            ),
        )
        for volume, mount in disk
    ]
    problems = [creation_problem(mount) for _, mount in disk]
    there = [
        slug
        for slug, state in zip(slugs, states, strict=True)
        if isinstance(state, DiskState) and state.exists and not state.unfinished
    ]
    together = _layout_problem(disk, problems, resolved)
    # The script never replaces an image.
    may_erase = disk[0][1].image is None and set(slugs) <= set(destroy_data)

    def plan(
        slug: VolumeSlug,
        state: DiskState | ProbeProblem,
        problem: CreationProblem | None,
    ) -> Creation:
        match state:
            case ProbeProblem():
                return Creation(slug, CreationKind.NOT_READ, state)
            case _ if slug in there:
                return Creation(slug, CreationKind.EXISTS)
            case _ if problem is not None:
                return Creation(
                    slug,
                    CreationKind.INCOMPLETE,
                    problem,
                    state.contents,
                )
            case _ if there:
                return Creation(slug, CreationKind.PARTLY_THERE, others=tuple(there))
            case _ if missing := tuple(s for s in slugs if s not in chosen):
                return Creation(slug, CreationKind.NOT_ALL_CHOSEN, others=missing)
            case _ if together is not None:
                return Creation(
                    slug,
                    CreationKind.INCOMPLETE,
                    together,
                    state.contents,
                )
            case _:
                return Creation(
                    slug,
                    _kind_of(state, may_erase=may_erase),
                    contents=state.contents,
                    others=tuple(s for s in slugs if s != slug),
                )

    return [
        plan(slug, state, problem)
        for slug, state, problem in zip(slugs, states, problems, strict=True)
    ]


def read_image(
    volume: Volume,
    image: str,
    new_image: str,
    resolved: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> DiskState:
    """
    Return the state of a disk image, as if its folder were the disk it is on.

    *new_image* is where the script has it until it is done.

    Raises :class:`DeviceProbeError` when a probe fails.
    """

    def test(option: str, path: str) -> bool:
        result = run(["test", option, path], volume, resolved, idempotent=True)
        # It exits with 1 for what is not there, and ssh with 255 without a connection.
        if result.returncode not in {0, 1}:
            command = "test"
            raise DeviceProbeError(command, result.returncode, result.stderr)
        return result.returncode == 0

    exists = test("-e", image)
    return DiskState(
        exists=exists,
        attached=exists or test("-d", str(PurePosixPath(image).parent)),
        unfinished=not exists and test("-e", new_image),
    )


def _kind_of(state: DiskState, *, may_erase: bool) -> CreationKind:
    """Return what can be done of a disk whose volumes the config describes fully."""
    match state:
        case DiskState(attached=False):
            return CreationKind.NOT_ATTACHED
        case DiskState(unfinished=True):
            return CreationKind.UNFINISHED
        # Before the contents: the disk can hold more than is recognized.
        case _ if may_erase:
            return CreationKind.HOLDS_DATA
        case _ if state.contents:
            return CreationKind.WOULD_DESTROY_DATA
        case _:
            return CreationKind.READY


def _layout_problem(
    disk: Sequence[_Drive],
    problems: Sequence[CreationProblem | None],
    resolved: ResolvedEndpoints,
) -> CreationProblem | None:
    """Return why the volumes of a disk cannot be created together."""
    failing = next(
        (
            volume.slug
            for (volume, _), problem in zip(disk, problems, strict=True)
            if problem is not None
        ),
        None,
    )
    if failing is not None:
        return CreationProblem(CreationProblemKind.OTHER_VOLUME, failing)
    layout = _lay_out(disk, resolved)
    return layout if isinstance(layout, CreationProblem) else None
