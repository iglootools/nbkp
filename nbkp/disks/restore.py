"""
What to undo of a mount, from the state a volume was found in.

nbkp records how it found each volume before it changes anything, and afterwards
undoes only the difference. See "Leaving volumes as they were found" in
docs/internals.md.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum, auto

from nbkp.config import UmountPolicy


@dataclass(frozen=True)
class FoundState:
    """How a volume was before nbkp unlocked or mounted it."""

    unlocked: bool
    """Whether its encryption was unlocked. True for an unencrypted volume, which
    has nothing to lock."""
    mounted: bool


class KeepReason(StrEnum):
    """Why unmounting left a volume mounted or unlocked, when nothing went wrong."""

    FOUND_MOUNTED = auto()
    """It was mounted before nbkp started."""
    FOUND_UNLOCKED = auto()
    """nbkp unmounted it, but it was unlocked before nbkp started."""
    UMOUNT_NEVER = auto()
    """Its policy is ``never``."""
    NOT_TOUCHED = auto()
    """nbkp did not get as far as unlocking or mounting it."""


@dataclass(frozen=True)
class UmountGoal:
    """Which steps to undo on a volume, and why not the others."""

    unmount: bool
    lock: bool
    kept: KeepReason | None = None


UMOUNT_AND_LOCK = UmountGoal(unmount=True, lock=True)
"""Unmount and lock, whoever mounted: what ``disks umount`` does."""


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
            return UmountGoal(unmount=False, lock=False, kept=KeepReason.UMOUNT_NEVER)
        case UmountPolicy.RESTORE, None:
            return UmountGoal(unmount=False, lock=False, kept=KeepReason.NOT_TOUCHED)
        case UmountPolicy.RESTORE, FoundState(mounted=True):
            return UmountGoal(unmount=False, lock=False, kept=KeepReason.FOUND_MOUNTED)
        case UmountPolicy.RESTORE, FoundState(unlocked=True):
            return UmountGoal(unmount=True, lock=False, kept=KeepReason.FOUND_UNLOCKED)
        case UmountPolicy.RESTORE, _:
            return UMOUNT_AND_LOCK


type UmountGoals = Mapping[str, UmountGoal]
"""What to undo on each volume, by slug; :data:`UMOUNT_AND_LOCK` for the others."""
