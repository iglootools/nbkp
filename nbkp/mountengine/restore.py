"""
What to undo of a mount, from the state a volume was found in.

nbkp records how it found each volume before it changes anything, and afterwards
undoes only the difference. See "Leaving volumes as they were found" in
docs/internals.md.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import StrEnum, auto

from nbkp.config import UmountPolicy, VolumeSlug


@dataclass(frozen=True)
class FoundState:
    """How a volume was before nbkp unlocked or mounted it."""

    unlocked: bool | None
    """Whether its encryption was unlocked. ``None`` for an unencrypted volume, which
    has nothing to lock."""
    mounted: bool
    attached: bool | None = None
    """Whether its disk image was attached. ``None`` for what is not attached in a
    step of its own: a drive, or an encrypted image on macOS."""


def found_with_image(found: FoundState, image_found: FoundState) -> FoundState:
    """
    Return how a volume was, from *image_found*, the state its disk image was found in.

    Volumes can share an image. The first one nbkp mounts attaches it, so the others are
    found attached by nbkp itself: nothing in an image that was closed could be open.
    """
    # An encrypted image on macOS is unlocked by attaching it, in one step.
    was_closed = image_found.attached is False or (
        image_found.attached is None and image_found.unlocked is False
    )
    return (
        FoundState(
            unlocked=None if found.unlocked is None else False,
            mounted=False,
            attached=image_found.attached,
        )
        if was_closed
        else found
    )


def found_with_container(found: FoundState, container_found: FoundState) -> FoundState:
    """
    Return how a logical volume was, from *container_found*.

    That is the state its encrypted volume was found in, which volumes can share as they
    do a disk image: the first one nbkp mounts unlocks it for the others.
    """
    return (
        replace(found, unlocked=False, mounted=False)
        if container_found.unlocked is False
        else found
    )


class KeepReason(StrEnum):
    """Why a volume was left mounted, unlocked or attached, when nothing went wrong."""

    FOUND_MOUNTED = auto()
    """It was mounted before nbkp started."""
    FOUND_UNLOCKED = auto()
    """nbkp unmounted it, but it was unlocked before nbkp started."""
    FOUND_ATTACHED = auto()
    """nbkp locked it, but its disk image was attached before nbkp started."""
    CONTAINER_IN_USE = auto()
    """nbkp unmounted it, but something else in its encrypted volume is mounted."""
    IMAGE_IN_USE = auto()
    """nbkp locked it, but something else in its disk image is mounted or unlocked."""
    UMOUNT_NEVER = auto()
    """Its policy is ``never``."""
    NOT_TOUCHED = auto()
    """nbkp did not get as far as unlocking or mounting it."""


@dataclass(frozen=True)
class UmountGoal:
    """Which steps to undo on a volume, and why not the others."""

    unmount: bool
    lock: bool
    detach: bool
    """Whether to detach its disk image. Without one, there is nothing to do."""
    kept: KeepReason | None = None
    image_loops: tuple[str, ...] = ()
    """The loop devices that nbkp knows its disk image was attached to. They tell what
    is left of it, should its drive be pulled out."""


UMOUNT_AND_LOCK = UmountGoal(unmount=True, lock=True, detach=True)
"""Unmount, lock and detach, whoever mounted: what ``disks umount`` does."""


def _keep(reason: KeepReason) -> UmountGoal:
    return UmountGoal(unmount=False, lock=False, detach=False, kept=reason)


def plan_umount(policy: UmountPolicy, found: FoundState | None) -> UmountGoal:
    """
    Decide what to undo on a volume found in the state *found*.

    *found* is ``None`` when nbkp stopped before it knew the state, and so before it
    changed anything.
    """
    match policy, found:
        case UmountPolicy.ALWAYS, _:
            return UMOUNT_AND_LOCK
        case UmountPolicy.NEVER, _:
            return _keep(KeepReason.UMOUNT_NEVER)
        case UmountPolicy.RESTORE, None:
            return _keep(KeepReason.NOT_TOUCHED)
        case UmountPolicy.RESTORE, FoundState(mounted=True):
            return _keep(KeepReason.FOUND_MOUNTED)
        case UmountPolicy.RESTORE, FoundState(unlocked=True):
            return UmountGoal(
                unmount=True,
                lock=False,
                detach=False,
                kept=KeepReason.FOUND_UNLOCKED,
            )
        case UmountPolicy.RESTORE, FoundState(attached=True):
            return UmountGoal(
                unmount=True,
                lock=True,
                detach=False,
                kept=KeepReason.FOUND_ATTACHED,
            )
        case UmountPolicy.RESTORE, _:
            return UMOUNT_AND_LOCK


type UmountGoals = Mapping[VolumeSlug, UmountGoal]
"""What to undo on each volume, by slug; :data:`UMOUNT_AND_LOCK` for the others."""
