"""
Dry-run planning for the mount lifecycle.

``disks mount --dry-run`` / ``disks umount --dry-run`` report what *would*
happen without running any command that changes the volume: the current state
is probed with the same read-only queries ``disks status`` uses, and the
lifecycle steps that state calls for are listed.
"""

import enum
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from nbkp.config import (
    Config,
    ContainerLocation,
    DiskImageMountConfig,
    FscryptMountConfig,
    GocryptfsMountConfig,
    ImageLocation,
    MountConfig,
    Volume,
    VolumeSlug,
    container_location,
    image_location,
    image_of,
)
from nbkp.disks.selection import lifecycle_volumes
from nbkp.disks.status import check_mount_status
from nbkp.mountengine.capabilities import MountCapabilities
from nbkp.mountengine.engines import engine_of
from nbkp.mountengine.results import MountFailureKind, missing_local_tool
from nbkp.remote.endpoints import ResolvedEndpoints
from nbkp.remote.errors import describe_error, ssh_connection_errors

type MountProbeFn = Callable[
    [Volume, MountConfig, ResolvedEndpoints],
    MountCapabilities,
]
"""Reads a volume's current mount state: :func:`check_mount_status` in
production, a fake in tests."""


class MountAction(enum.StrEnum):
    """A mutating lifecycle step."""

    COMPACT = enum.auto()
    """Of the disk image, before attaching it."""
    ATTACH = enum.auto()
    UNLOCK = enum.auto()
    MOUNT = enum.auto()
    UNMOUNT = enum.auto()
    LOCK = enum.auto()
    DETACH = enum.auto()


class PlanReasonKind(enum.StrEnum):
    """Why a plan holds no (further) action, or cannot say what the run would do."""

    DEVICE_NOT_PRESENT = enum.auto()
    IMAGE_NOT_FOUND = enum.auto()
    FOLDER_NOT_FOUND = enum.auto()
    """There is no encrypted folder."""
    IMAGE_LEFT_OPEN = enum.auto()
    IMAGE_MISMATCH = enum.auto()
    """The disk image does not hold the configured UUID, so mounting would fail."""
    VOLUME_UUID_MISSING = enum.auto()
    """The disk image holds several volumes, and the config does not say which."""
    DRIVE_NOT_SET_UP = enum.auto()
    """Its config has no UUID to find it by yet."""
    PASSPHRASE_ID_MISSING = enum.auto()
    """It is encrypted, but its config names no passphrase, so mounting would fail."""
    ALREADY_MOUNTED = enum.auto()
    NOT_MOUNTED = enum.auto()
    STATE_UNKNOWN = enum.auto()
    """A probe left the device state unknown."""
    TOOL_NOT_INSTALLED = enum.auto()
    UNREACHABLE = enum.auto()


#: The reasons a volume's state could not be probed.
PROBE_FAILURES: frozenset[PlanReasonKind] = frozenset(
    {
        PlanReasonKind.STATE_UNKNOWN,
        PlanReasonKind.TOOL_NOT_INSTALLED,
        PlanReasonKind.UNREACHABLE,
    },
)


@dataclass(frozen=True)
class PlanReason:
    """
    Why a plan holds no (further) action, with the facts that explain it.

    Each field is set only for the kind it applies to; the text users see is
    rendered by ``nbkp.disks.output``.
    """

    kind: PlanReasonKind
    mounted_at: str | None = None
    """``ALREADY_MOUNTED``: where the volume is mounted."""
    tool: str | None = None
    """``TOOL_NOT_INSTALLED``: the local tool that is missing."""
    error: str | None = None
    """``UNREACHABLE``: the first line of the connection error."""


@dataclass(frozen=True)
class VolumePlan:
    """The lifecycle steps a dry run would take on one volume, in order."""

    volume_slug: VolumeSlug
    actions: tuple[MountAction, ...]
    reason: PlanReason | None = None
    """Why nothing (more) would be done, or why the state is unknown."""

    @property
    def probe_failed(self) -> bool:
        """
        Return whether the volume's state could not be probed.

        The plan then cannot say what the real run would do.
        """
        return self.reason is not None and self.reason.kind in PROBE_FAILURES


@dataclass(frozen=True)
class _EarlierSteps:
    """What the plan has already done to the place that holds a volume, and others."""

    opened: bool = False
    """Whether it attached the disk image, or unlocked the encrypted volume."""
    unmounted: frozenset[str] = frozenset()
    """The mountpoints of the volumes in it that it unmounted."""


@dataclass(frozen=True)
class _Earlier:
    """What it did to each of the two places a volume can share."""

    image: _EarlierSteps = _EarlierSteps()
    container: _EarlierSteps = _EarlierSteps()


def _mount_actions(
    mount: MountConfig,
    caps: MountCapabilities,
    earlier: _Earlier,
) -> tuple[tuple[MountAction, ...], PlanReason | None]:
    match (caps.device_present, caps.mounted):
        case _ if caps.mount_failure_reason is MountFailureKind.DRIVE_NOT_SET_UP:
            return (), PlanReason(PlanReasonKind.DRIVE_NOT_SET_UP)
        case (False, _):
            return (), PlanReason(
                PlanReasonKind.IMAGE_NOT_FOUND
                if image_of(mount) is not None
                else PlanReasonKind.FOLDER_NOT_FOUND
                if isinstance(mount, GocryptfsMountConfig | FscryptMountConfig)
                else PlanReasonKind.DEVICE_NOT_PRESENT,
            )
        case _ if caps.mount_failure_reason is MountFailureKind.IMAGE_LEFT_OPEN:
            return (), PlanReason(PlanReasonKind.IMAGE_LEFT_OPEN)
        case (_, True):
            return (), PlanReason(
                PlanReasonKind.ALREADY_MOUNTED,
                mounted_at=caps.effective_path,
            )
        case _ if caps.mount_failure_reason is MountFailureKind.IMAGE_MISMATCH:
            return (), PlanReason(PlanReasonKind.IMAGE_MISMATCH)
        case _ if caps.mount_failure_reason is MountFailureKind.VOLUME_UUID_MISSING:
            return (), PlanReason(PlanReasonKind.VOLUME_UUID_MISSING)
        case _ if caps.mount_failure_reason is MountFailureKind.PASSPHRASE_ID_MISSING:
            return (), PlanReason(PlanReasonKind.PASSPHRASE_ID_MISSING)
        case _:
            return (
                *(
                    (MountAction.COMPACT,)
                    if _compacts(mount, caps) and not earlier.image.opened
                    else ()
                ),
                *(
                    (MountAction.ATTACH,)
                    if caps.attached is False and not earlier.image.opened
                    else ()
                ),
                *(
                    (MountAction.UNLOCK,)
                    if engine_of(mount).encrypted
                    and caps.unlocked is not True
                    and not earlier.container.opened
                    and not (
                        earlier.image.opened and _unlocks_by_attaching(mount, caps)
                    )
                    else ()
                ),
                MountAction.MOUNT,
            ), None


def _compacts(mount: MountConfig, caps: MountCapabilities) -> bool:
    """Return whether mounting compacts the image first, as it does to a closed one."""
    return (
        isinstance(mount, DiskImageMountConfig)
        and mount.compacts_before_mount
        and caps.attached is not True
        and caps.unlocked is not True
    )


def _unlocks_by_attaching(mount: MountConfig, caps: MountCapabilities) -> bool:
    """Return whether unlocking the volume attaches its image, and locking detaches."""
    return image_of(mount) is not None and caps.attached is None


def _umount_actions(
    mount: MountConfig,
    caps: MountCapabilities,
    earlier: _Earlier,
) -> tuple[tuple[MountAction, ...], PlanReason | None]:
    own = {caps.effective_path}
    others = set(caps.image_mountpoints) - own - earlier.image.unmounted
    beside = set(caps.container_mountpoints) - own - earlier.container.unmounted
    actions = (
        *([MountAction.UNMOUNT] if caps.mounted is True else []),
        *(
            [MountAction.LOCK]
            if engine_of(mount).encrypted
            and caps.unlocked is True
            and not beside
            and not (others and _unlocks_by_attaching(mount, caps))
            else []
        ),
        *([MountAction.DETACH] if caps.attached is True and not others else []),
    )
    return actions, (None if actions else PlanReason(PlanReasonKind.NOT_MOUNTED))


def _plan_one(
    volume: Volume,
    mount: MountConfig,
    resolved: ResolvedEndpoints,
    *,
    mounting: bool,
    probe: MountProbeFn,
    earlier: _Earlier,
) -> tuple[VolumePlan, _Earlier]:
    """Return the plan of one volume, and what is then done to what it is in."""
    try:
        caps = probe(volume, mount, resolved)
    except ssh_connection_errors() as e:
        return VolumePlan(volume.slug, (), _probe_error_reason(volume, e)), earlier
    if _state_unknown(mount, caps):
        unknown = PlanReason(PlanReasonKind.STATE_UNKNOWN)
        return VolumePlan(volume.slug, (), unknown), earlier
    actions, reason = (
        _mount_actions(mount, caps, earlier)
        if mounting
        else _umount_actions(mount, caps, earlier)
    )
    path = caps.effective_path
    unmounted = (
        frozenset({path})
        if MountAction.UNMOUNT in actions and path is not None
        else frozenset[str]()
    )
    unlocks = MountAction.UNLOCK in actions
    return VolumePlan(volume.slug, actions, reason), _Earlier(
        image=_EarlierSteps(
            opened=earlier.image.opened
            or MountAction.ATTACH in actions
            or (unlocks and _unlocks_by_attaching(mount, caps)),
            unmounted=earlier.image.unmounted | unmounted,
        ),
        container=_EarlierSteps(
            opened=earlier.container.opened or unlocks,
            unmounted=earlier.container.unmounted | unmounted,
        ),
    )


def _probe_error_reason(volume: Volume, error: BaseException) -> PlanReason:
    """
    Return why a volume's state could not be probed.

    A local tool not installed, or the host unreachable.
    """
    match missing_local_tool(volume, error):
        case str() as tool:
            return PlanReason(PlanReasonKind.TOOL_NOT_INSTALLED, tool=tool)
        case None:
            return PlanReason(PlanReasonKind.UNREACHABLE, error=describe_error(error))


def _state_unknown(mount: MountConfig, caps: MountCapabilities) -> bool:
    """
    Return whether a probe left the state unknown.

    A failed ``lsblk``/``findmnt`` probe leaves the state ``None`` rather than raising,
    and a plan built on it would read ``None`` as "not mounted".
    """
    return caps.device_present is not False and (
        caps.mounted is None or (engine_of(mount).encrypted and caps.unlocked is None)
    )


def plan_lifecycle(
    config: Config,
    resolved: ResolvedEndpoints,
    *,
    mounting: bool,
    names: list[VolumeSlug] | None = None,
    mounted: Config | None = None,
    probe: MountProbeFn = check_mount_status,
) -> list[VolumePlan]:
    """
    Plan mount (``mounting=True``) or umount steps for mount-managed volumes.

    *mounted* orders them as :func:`~nbkp.disks.selection.lifecycle_volumes` does.
    """
    plans: list[VolumePlan] = []
    done: dict[ImageLocation | ContainerLocation, _EarlierSteps] = {}
    # A loop: each plan depends on what the ones before did to what they share.
    for _slug, volume, mount in lifecycle_volumes(
        config,
        resolved,
        names,
        mounting=mounting,
        mounted=mounted,
    ):
        image, container = image_location(volume), container_location(volume)
        plan, now = _plan_one(
            volume,
            mount,
            resolved,
            mounting=mounting,
            probe=probe,
            earlier=_Earlier(
                image=_steps_at(image, done),
                container=_steps_at(container, done),
            ),
        )
        plans.append(plan)
        if image is not None:
            done[image] = now.image
        if container is not None:
            done[container] = now.container
    return plans


def _steps_at[L](place: L | None, done: Mapping[L, _EarlierSteps]) -> _EarlierSteps:
    return done.get(place, _EarlierSteps()) if place is not None else _EarlierSteps()


def plan_incomplete(plans: Sequence[VolumePlan]) -> bool:
    """
    Whether a volume's state could not be probed.

    The real run would fail on it too, so a dry run that cannot tell what it
    would do must not report success.
    """
    return any(plan.probe_failed for plan in plans)
