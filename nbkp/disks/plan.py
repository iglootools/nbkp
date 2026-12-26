"""
Dry-run planning for the mount lifecycle.

``disks mount --dry-run`` / ``disks umount --dry-run`` report what *would*
happen without running any command that changes the volume: the current state
is probed with the same read-only queries ``disks status`` uses, and the
lifecycle steps that state calls for are listed.
"""

import enum
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from nbkp.config import Config, MountConfig, Volume, image_of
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
    IMAGE_MISMATCH = enum.auto()
    """The disk image does not hold the configured UUID, so mounting would fail."""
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

    volume_slug: str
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


def _mount_actions(
    mount: MountConfig,
    caps: MountCapabilities,
) -> tuple[tuple[MountAction, ...], PlanReason | None]:
    match (caps.device_present, caps.mounted):
        case (False, _):
            return (), PlanReason(
                PlanReasonKind.DEVICE_NOT_PRESENT
                if image_of(mount) is None
                else PlanReasonKind.IMAGE_NOT_FOUND,
            )
        case (_, True):
            return (), PlanReason(
                PlanReasonKind.ALREADY_MOUNTED,
                mounted_at=caps.effective_path,
            )
        case _ if caps.mount_failure_reason is MountFailureKind.IMAGE_MISMATCH:
            return (), PlanReason(PlanReasonKind.IMAGE_MISMATCH)
        case _ if caps.mount_failure_reason is MountFailureKind.PASSPHRASE_ID_MISSING:
            return (), PlanReason(PlanReasonKind.PASSPHRASE_ID_MISSING)
        case _:
            return (
                *((MountAction.ATTACH,) if caps.attached is False else ()),
                *(
                    (MountAction.UNLOCK,)
                    if engine_of(mount).encrypted and caps.unlocked is not True
                    else ()
                ),
                MountAction.MOUNT,
            ), None


def _umount_actions(
    mount: MountConfig,
    caps: MountCapabilities,
) -> tuple[tuple[MountAction, ...], PlanReason | None]:
    actions = (
        *([MountAction.UNMOUNT] if caps.mounted is True else []),
        *(
            [MountAction.LOCK]
            if engine_of(mount).encrypted and caps.unlocked is True
            else []
        ),
        *([MountAction.DETACH] if caps.attached is True else []),
    )
    return actions, (None if actions else PlanReason(PlanReasonKind.NOT_MOUNTED))


def _plan_one(
    volume: Volume,
    mount: MountConfig,
    resolved: ResolvedEndpoints,
    *,
    mounting: bool,
    probe: MountProbeFn,
) -> VolumePlan:
    try:
        caps = probe(volume, mount, resolved)
    except ssh_connection_errors() as e:
        return VolumePlan(volume.slug, (), _probe_error_reason(volume, e))
    if _state_unknown(mount, caps):
        return VolumePlan(volume.slug, (), PlanReason(PlanReasonKind.STATE_UNKNOWN))
    else:
        actions, reason = (
            _mount_actions(mount, caps) if mounting else _umount_actions(mount, caps)
        )
        return VolumePlan(volume.slug, actions, reason)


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
    names: list[str] | None = None,
    probe: MountProbeFn = check_mount_status,
) -> list[VolumePlan]:
    """Plan mount (``mounting=True``) or umount steps for mount-managed volumes."""
    return [
        _plan_one(vol, mount, resolved, mounting=mounting, probe=probe)
        for _slug, vol, mount in lifecycle_volumes(
            config,
            resolved,
            names,
            mounting=mounting,
        )
    ]


def plan_incomplete(plans: Sequence[VolumePlan]) -> bool:
    """
    Whether a volume's state could not be probed.

    The real run would fail on it too, so a dry run that cannot tell what it
    would do must not report success.
    """
    return any(plan.probe_failed for plan in plans)
